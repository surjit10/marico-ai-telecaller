"""Conversation orchestrator: retailer utterance -> LLM -> tool calls -> spoken reply.

Design notes (explainable in Round 2):
  * Progressive disclosure: the system prompt only knows the shop name/city until verify_identity
    returns "confirmed"; then the compact call brief is added.
  * Token budget (free tiers): only the last N exchanges are sent, cut at a clean user boundary;
    the live cart state is appended to the newest user message instead of being remembered.
  * Resilience: a rate-limited/unreachable primary LLM falls back to a second provider if configured,
    otherwise the agent says a short holding line instead of crashing.
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field

from app import config, records
from app.data_store import DataStore, get_store
from app.language import (CLOSING_LINE, CONFIRM_ASK_LINE, HOLDING_LINE, NO_RESPONSE_END_LINE, ORDER_DONE_LINE,
                          REPROMPT_LINE, claims_order_placed, detect_switch, greeting, line)
from app.llm import LLMError, LLMReply, make_fallback_chain, make_llm
from app.timeparse import parse_callback_time
from app.tools import PRE_VERIFY_TOOL_DEFS, TOOL_DEFS, CallSession, execute_tool

KICKOFF = "[Call connected. The retailer picked up and said: \"Hello?\"]"
# errors worth retrying on the next model in the chain (auth errors are a config problem -> raised)
FALLBACK_KINDS = ("rate_limit", "connection", "other", "bad_request")
LOW_STT_CONFIDENCE = 0.6
FALSE_CLAIM_CORRECTION = (
    "[system check, not the retailer: your last reply said the order is placed/confirmed or gave an order number, "
    "but confirm_order was NOT called and NO order exists. That reply was not spoken. If the retailer clearly said "
    "yes to the latest full read-back, call confirm_order now with their words and give the short_ref it returns. "
    "Otherwise ask them to confirm. Never invent an order number.]")
TOOL_JSON = re.compile(r'\{\s*"[A-Za-z_]+"\s*:')          # a JSON object written into the spoken reply
TOOL_JSON_CORRECTION = (
    "[system check, not the retailer: your last reply contained raw JSON / tool arguments as text, so it was not "
    "spoken. Call tools only through function calling, then speak to the retailer in plain sentences.]")
DEVANAGARI_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")
GOODBYE = re.compile(r"dhanyavaad|dhanyawad|धन्यवाद|thank|நன்றி", re.IGNORECASE)


def speakable(text: str) -> str:
    """Replies are spoken on a phone line: strip markdown (bold, bullets, headings) and collapse line breaks."""
    text = re.sub(r"[*_`#]{1,3}", "", text or "")
    text = re.sub(r"(?m)^\s*(?:[-•]|\d+[.)])\s+", "", text)          # list markers at line start
    text = re.sub(r"\s*\n+\s*", " ", text)
    text = re.sub(r"([?!।])(?=[^\s?!।\d])", r"\1 ", text)              # "theek hai?Ji" -> "theek hai? Ji"
    return re.sub(r"\s{2,}", " ", text).strip()


@dataclass
class AgentTurn:
    text: str
    tool_trace: list[dict] = field(default_factory=list)
    state: dict = field(default_factory=dict)
    ended: bool = False
    latency_ms: int = 0
    usage: dict = field(default_factory=dict)
    error: str | None = None


class Agent:
    def __init__(self, retailer_id: str, llm=None, store: DataStore | None = None, call_id: str | None = None,
                 fallback_llm="auto", log: bool = True, hindi_script: str | None = None):
        self.store = store or get_store()
        # per-call override: voice calls use Devanagari (Hindi TTS voices read it far better than Hinglish)
        self.hindi_script = (hindi_script or config.HINDI_SCRIPT).lower()
        self.session = CallSession(self.store, retailer_id, call_id)
        self.llm = llm or make_llm()
        if fallback_llm == "auto":
            self.fallbacks = make_fallback_chain()
        elif fallback_llm is None:
            self.fallbacks = []
        else:
            self.fallbacks = list(fallback_llm) if isinstance(fallback_llm, (list, tuple)) else [fallback_llm]
        self.messages: list[dict] = []
        self.silences = 0                       # consecutive turns with no response (CS22)
        self.log = log
        self.totals = {"input_tokens": 0, "output_tokens": 0, "llm_calls": 0}
        self._base_prompt = (config.PROMPTS_DIR / "system.md").read_text(encoding="utf-8")

    # ------------------------------------------------------------------ prompt & context
    def system_prompt(self) -> str:
        r = self.session.retailer
        hindi_rule = ("natural shop-floor Hinglish written in Latin letters (e.g. 'Ji, kitne pieces bhej doon?')."
                      if self.hindi_script == "roman" else "Hindi in Devanagari script.")
        prompt = self._base_prompt.format(agent_name=config.AGENT_NAME, shop_name=r["name"], city=r["city"],
                                          language=r["language"], sim_date=config.SIM_DATE.isoformat(),
                                          hindi_rule=hindi_rule)
        if self.session.identity == "confirmed":
            from app.recommender import compact_brief_for_llm
            prompt += ("\nCALL BRIEF (from data; use it, do not read it out):\n"
                       + json.dumps(compact_brief_for_llm(self.session.brief), ensure_ascii=False))
        return prompt

    def _context(self, provider: str) -> list[dict]:
        """History sent to the LLM. Append-only (never edited) so paid models' history checks and prompt
        caching stay valid; on free providers only the last N exchanges are sent (token budget)."""
        msgs = self.messages
        if provider == "anthropic":
            return msgs
        user_idx = [i for i, m in enumerate(msgs) if m["role"] == "user"]
        if len(user_idx) > config.HISTORY_TURNS_KEPT:
            msgs = msgs[user_idx[-config.HISTORY_TURNS_KEPT]:]
            user_idx = [i for i, m in enumerate(msgs) if m["role"] == "user"]
        last_user = user_idx[-1] if user_idx else 0
        out = []
        for i, m in enumerate(msgs):            # shorten tool results from earlier turns (token budget)
            if m["role"] == "tool" and i < last_user and len(m["content"]) > config.OLD_TOOL_RESULT_CHARS:
                m = {**m, "content": m["content"][:config.OLD_TOOL_RESULT_CHARS] + "…(truncated)"}
            out.append(m)
        return out

    def _tools(self, provider: str) -> list[dict]:
        # free providers: before identity is verified only the 6 relevant tools are sent (saves ~1/2 the tokens).
        # paid (Anthropic): keep the tool list constant so prompt caching and preserved thinking stay valid.
        if self.session.identity == "confirmed" or provider == "anthropic":
            return TOOL_DEFS
        return PRE_VERIFY_TOOL_DEFS

    def _state_note(self) -> str:
        s = self.session.snapshot()
        cart = ", ".join(f"{c['product']} x{c['qty']}" for c in s["cart"]) or "empty"
        return (f"language={s['language']}; identity={s['identity']}; order={cart}; total=Rs {s['cart_total_inr']}; "
                f"readback_current={s['readback_current']}; order_placed={bool(s['order_id'])}; "
                f"offers_made={self.session.offers}")

    # ------------------------------------------------------------------ LLM with fallback
    def _chat(self) -> LLMReply:
        """Primary model first; on rate limit / outage try each backup in order for THIS request only."""
        last_exc: LLMError | None = None
        for llm in [self.llm, *self.fallbacks]:
            try:
                provider = getattr(llm, "provider", "")
                return llm.chat(self.system_prompt(), self._context(provider), self._tools(provider))
            except LLMError as exc:
                if exc.kind not in FALLBACK_KINDS:
                    raise
                last_exc = exc
                self._log({"event": "llm_fallback", "from": f"{llm.provider}:{llm.model}", "reason": str(exc)[:160]})
        raise last_exc

    # ------------------------------------------------------------------ public API
    def start(self) -> AgentTurn:
        s = self.session
        self._log({"event": "call_start", "retailer_id": s.retailer["retailer_id"], "language": s.language,
                   "provider": getattr(self.llm, "provider", "?"), "model": getattr(self.llm, "model", "?")})
        if self.store.is_dnc(s.retailer["retailer_id"]):           # second DNC check at dial time
            s.ended, s.outcome = True, "blocked_dnc"
            self._log({"event": "call_blocked", "reason": "DNC"})
            return AgentTurn(text="", state=s.snapshot(), ended=True, error="Retailer is on the Do-Not-Call list.")
        self.messages.append({"role": "user", "content": KICKOFF})
        text = greeting(s.language, self.hindi_script, agent=config.AGENT_NAME, shop=s.retailer["name"])
        if text:
            self.messages.append({"role": "assistant", "content": text, "tool_calls": []})
            self._log({"event": "agent", "text": text, "templated": True})
            return AgentTurn(text=text, state=s.snapshot())
        return self._run_loop()                                     # unknown language: LLM writes the greeting

    def respond(self, retailer_text: str, stt_confidence: float | None = None) -> AgentTurn:
        """One retailer turn. stt_confidence (0-1) comes from speech recognition when the turn was spoken."""
        s = self.session
        if s.ended:
            return AgentTurn(text="", state=s.snapshot(), ended=True)
        said = retailer_text.strip()
        s.order.retailer_turns += 1
        if said:
            s.recent_utterances.append(said)
            # unambiguous language switches are applied in code before the LLM runs (S1 / CS05)
            switch = detect_switch(said, s.language, s.retailer["language"])
            if switch:
                self._log({"event": "language_switch", "from": s.language, "to": switch, "by": "code"})
                s.language = switch
        if not said:
            return self._silence()
        self.silences = 0
        content = said
        if stt_confidence is not None and stt_confidence < LOW_STT_CONFIDENCE:   # CS18
            content += (f"\n[speech recognition unsure (confidence {stt_confidence:.2f}): do not add or change "
                        "any order line from this turn; ask the retailer to repeat the product and quantity]")
        # live state is frozen into the message when it arrives (history is never edited afterwards)
        self.messages.append({"role": "user", "content": f"{content}\n[state: {self._state_note()}]",
                              "display": content})
        self._log({"event": "retailer", "text": content, "stt_confidence": stt_confidence})
        return self._run_loop()

    def _silence(self) -> AgentTurn:
        """CS22, handled in code (seen live: the model hung up after ONE silence). 1st silence -> fixed re-prompt
        with no LLM call; 2nd in a row -> end the call politely and schedule a retry; a draft cart is never placed."""
        s = self.session
        self.silences += 1
        self.messages.append({"role": "user", "content": f"[no response from the retailer]\n[state: {self._state_note()}]",
                              "display": "[no response]"})
        self._log({"event": "retailer", "text": "[no response]", "silence_count": self.silences})
        if self.silences < 2:
            text = self._line(REPROMPT_LINE)
        else:
            text = self._line(NO_RESPONSE_END_LINE)
            retry = parse_callback_time("45 minutes", s.now, s.retailer["calling_window"])
            reason = "draft order not confirmed" if s.order.cart.lines else "no response"
            s.task_row("callback", callback_at=retry["callback_at"], requested_text="no response twice", reason=reason)
            s.ended, s.outcome = True, "no_response"
        self.messages.append({"role": "assistant", "content": text, "tool_calls": []})
        self._log({"event": "agent", "text": text, "templated": True})
        if s.ended:
            self._log({"event": "call_end", "outcome": s.outcome, "summary": "no response twice", "totals": self.totals})
        return AgentTurn(text=text, state=s.snapshot(), ended=s.ended)

    # ------------------------------------------------------------------ what was actually SAID (checked in code)
    @staticmethod
    def _numbers(text: str) -> set[str]:
        t = text.translate(DEVANAGARI_DIGITS)
        t = re.sub(r"(?<=\d),(?=\d)", "", t)                     # "2,112" -> "2112"
        return set(re.findall(r"\d+", t))

    def _note_spoken_readback(self, text: str) -> None:
        """Seen live: the model read the order back in its own words without get_order_summary, so the retailer's
        "haan" was refused once. If the reply itself states every line (brand, pack, quantity) and the total of
        the CURRENT cart, code records that as the read-back - it is verified against what was actually spoken."""
        order = self.session.order
        cart = order.cart
        if not cart.lines or order.confirmed_order or cart.readback_version == cart.version:
            return
        nums, low = self._numbers(text), text.lower()
        if str(cart.total) not in nums:
            return
        for ln in cart.lines.values():
            p = self.store.product(ln.sku_id)
            pack_num = (re.findall(r"\d+", p.pack_size) or [""])[0]
            if p.brand.lower() not in low or str(ln.qty_units) not in nums or pack_num not in nums:
                return
        cart.readback_version = cart.version
        order.readback_turn = order.retailer_turns
        self._log({"event": "readback_spoken", "cart_version": cart.version, "total": cart.total})

    def _note_spoken_offers(self, text: str) -> None:
        """Seen live: a cross-sell was offered but record_offer was never called. An offer of the brief's cross-sell
        or upsell product is detected from the reply, so the 1-offer limit and offers.csv hold either way."""
        s, low = self.session, text.lower()
        nums = self._numbers(text)
        brief = s.brief
        picks = [("cross_sell", (brief.get("cross_sell") or {}).get("sku_id")),
                 ("upsell", (brief.get("upsell") or {}).get("to_sku"))]
        for kind, sku in picks:
            if not sku or sku in s.offered_skus or sku in s.order.cart.lines:
                continue
            p = self.store.product(sku)
            pack_num = (re.findall(r"\d+", p.pack_size) or [""])[0]
            if p.name.lower() in low and pack_num in nums:
                s.offers[kind] += 1
                s.offered_skus.add(sku)
                s.task_row("offer", offer_type=kind, sku_id=sku, response="offered", reason="detected in agent speech")
                self._log({"event": "offer_detected", "offer_type": kind, "sku_id": sku})

    def _line(self, table: dict, **fmt) -> str:
        """A fixed line in the call's current language (and Hindi script)."""
        return line(table, self.session.language, self.hindi_script, **fmt)

    def _recovery_line(self) -> str:
        """What to say when the LLM fails mid-turn and nothing has been said yet."""
        order = self.session.order.confirmed_order
        if order:
            return self._line(ORDER_DONE_LINE, ref=order["order_id"][-4:])
        return self._line(HOLDING_LINE)

    def hangup(self) -> dict:
        """Retailer hung up / line dropped. Never place an unconfirmed order; keep a callback for the draft."""
        s = self.session
        if not s.ended:
            if s.order.cart.lines and not s.order.confirmed_order:
                s.task_row("callback", callback_at="", requested_text="line dropped mid-order",
                           reason="draft order not confirmed")
                s.outcome = "callback"
            s.ended = True
            s.outcome = s.outcome or "no_response"
            self._log({"event": "hangup", "outcome": s.outcome})
        return s.snapshot()

    # ------------------------------------------------------------------ core loop
    def _run_loop(self) -> AgentTurn:
        t0 = time.perf_counter()
        had_order = bool(self.session.order.confirmed_order)
        spoken: list[str] = []
        trace: list[dict] = []
        usage = {"input_tokens": 0, "output_tokens": 0}
        error = self._rounds(spoken, trace, usage)

        # Guard (seen live): gpt-oss wrote tool arguments as text ('{"retailer_utterance": "..."}') instead of
        # calling the tool, and it was spoken. Raw JSON is never spoken; the model is corrected once.
        if TOOL_JSON.search(" ".join(spoken)):
            self._log({"event": "tool_json_as_text", "text": " ".join(spoken)[:300]})
            spoken.clear()
            self.messages.append({"role": "user", "content": TOOL_JSON_CORRECTION})
            error = self._rounds(spoken, trace, usage) or error
            if not spoken or TOOL_JSON.search(" ".join(spoken)):
                spoken[:] = [self._recovery_line()]

        # Guard (seen live): the model told the retailer "order confirmed, number MO-…" without calling
        # confirm_order. Such a reply is never spoken; the model is corrected once, then a safe re-ask is used.
        s = self.session
        if s.order.cart.lines and not s.order.confirmed_order and claims_order_placed(" ".join(spoken)):
            self._log({"event": "false_order_claim", "text": " ".join(spoken)[:300]})
            spoken.clear()
            if s.ended:                                  # it may also have ended the call; the retailer heard nothing
                s.ended, s.outcome = False, None
            self.messages.append({"role": "user", "content": FALSE_CLAIM_CORRECTION})
            error = self._rounds(spoken, trace, usage) or error
            if not s.order.confirmed_order and (not spoken or claims_order_placed(" ".join(spoken))):
                spoken[:] = [self._line(CONFIRM_ASK_LINE)]
                s.ended, s.outcome = False, None

        text = speakable(" ".join(spoken))
        order = self.session.order.confirmed_order
        if order and not had_order:
            # the order was placed this turn: the retailer must always hear the order number
            if order["order_id"][-4:] not in text:
                done = self._line(ORDER_DONE_LINE, ref=order["order_id"][-4:])
                text = done if text in ("", self._line(CLOSING_LINE)) else f"{done} {text}"
            # seen live: the model said goodbye but did not end the call. Unless it asked something, end it here.
            if not self.session.ended and not text.rstrip().endswith(("?", "？")):
                self.session.ended, self.session.outcome = True, "order_placed"
                self._log({"event": "auto_end_after_order"})
            if self.session.ended and not GOODBYE.search(text):
                text += " " + self._line(CLOSING_LINE)
        if not text:                    # never leave the retailer in silence
            text = self._line(CLOSING_LINE) if self.session.ended else "Ji?"
        self._note_spoken_readback(text)
        self._note_spoken_offers(text)
        latency = int((time.perf_counter() - t0) * 1000)
        self._log({"event": "agent", "text": text, "latency_ms": latency})
        if self.session.ended:
            self._log({"event": "call_end", "outcome": self.session.outcome, "summary": self.session.summary,
                       "totals": self.totals})
        return AgentTurn(text=text, tool_trace=trace, state=self.session.snapshot(), ended=self.session.ended,
                         latency_ms=latency, usage=usage, error=error)

    def _rounds(self, spoken: list[str], trace: list[dict], usage: dict) -> str | None:
        """Model ↔ tools rounds for one turn. Appends what is said to `spoken`; returns an error string or None."""
        error = None
        for _ in range(config.MAX_TOOL_ROUNDS_PER_TURN):
            try:
                reply = self._chat()
            except LLMError as exc:
                if exc.kind == "auth":
                    raise
                error = str(exc)[:300]
                self._log({"event": "llm_error", "kind": exc.kind, "message": error})
                if not spoken:                  # a reply already spoken this turn stands on its own
                    spoken.append(self._recovery_line())
                break
            self.totals["llm_calls"] += 1
            for k in usage:
                usage[k] += reply.usage.get(k, 0)
                self.totals[k] += reply.usage.get(k, 0)
            self.messages.append(reply.assistant_message)
            self._log({"event": "llm", "provider": reply.provider, "model": reply.model,
                       "latency_ms": reply.latency_ms, "usage": reply.usage,
                       "tool_calls": [c.name for c in reply.tool_calls]})
            if reply.text:
                spoken.append(reply.text)
            if not reply.tool_calls:
                break
            for call in reply.tool_calls:
                t_tool = time.perf_counter()
                result = execute_tool(self.session, call.name, call.arguments)
                ms = int((time.perf_counter() - t_tool) * 1000)
                trace.append({"tool": call.name, "args": call.arguments, "result": result, "ms": ms})
                self.messages.append({"role": "tool", "tool_call_id": call.id, "name": call.name,
                                      "content": json.dumps(result, ensure_ascii=False, default=str)})
                self._log({"event": "tool", "tool": call.name, "args": call.arguments, "result": result, "ms": ms})
            if self.session.ended:
                break
        else:
            if not spoken:
                spoken.append(self._recovery_line())
            error = "tool-round limit reached"
        return error

    def _log(self, event: dict) -> None:
        if self.log:
            records.append_call_log(self.session.call_id, {"ts": time.time(), **event})
