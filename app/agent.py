"""Conversation orchestrator: retailer utterance -> LLM -> tool calls -> reply text.

* Progressive disclosure: the system prompt contains only the shop name and city until
  verify_identity returns "confirmed"; the call brief is added after that.
* Token budget: on free-tier providers only the last N exchanges are sent, and the current cart
  state is attached to the newest user message rather than kept in history.
* Resilience: on a rate limit or provider error the request moves to the next model in the
  fallback chain; if every model fails, a short holding line is returned instead of an error.
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field

from app import config, records
from app.data_store import DataStore, get_store
from app.language import (ASK_AGAIN_LINE, CLOSING_LINE, COMPLAINT_LOGGED_LINE, CONFIRM_ASK_LINE, HOLDING_LINE,
                          NO_RESPONSE_END_LINE, ORDER_DONE_LINE, REPROMPT_LINE, claims_order_placed,
                          complaint_category, detect_switch, greeting, line)
from app.llm import LLMError, LLMReply, make_fallback_chain, make_llm
from app.timeparse import parse_callback_time
from app.tools import PRE_VERIFY_TOOL_DEFS, TOOL_DEFS, CallSession, execute_tool

KICKOFF = "[Call connected. The retailer picked up and said: \"Hello?\"]"
# error kinds retried on the next model in the chain; auth errors are configuration problems and are raised
FALLBACK_KINDS = ("rate_limit", "connection", "other", "bad_request")
LOW_STT_CONFIDENCE = 0.6
FALSE_CLAIM_CORRECTION = (
    "[system check, not the retailer: your last reply said the order is placed/confirmed or gave an order number, "
    "but confirm_order was NOT called and NO order exists. That reply was not spoken. If the retailer clearly said "
    "yes to the latest full read-back, call confirm_order now with their words and give the short_ref it returns. "
    "Otherwise ask them to confirm. Never invent an order number.]")
TOOL_JSON = re.compile(r'\{\s*"[A-Za-z_]+"\s*:')          # JSON object embedded in reply text
TOOL_JSON_CORRECTION = (
    "[system check, not the retailer: your last reply contained raw JSON / tool arguments as text, so it was not "
    "spoken. Call tools only through function calling, then speak to the retailer in plain sentences.]")
ADDED_VERB = re.compile(
    r"\b(added|have added|i've added|noted|put down)\b|\bjod\s+di(ya|ye|e)?\b|\badd\s+kar\s+di(ya|ye|e)?\b"
    r"|\badd\s+ki(ya|ye)\b|\bnote\s+kar\s+li(ya|ye|e)?\b|\bdaal\s+di(ya|ye|e)?\b|\blikh\s+li(ya|ye|e)?\b"
    r"|\bkar\s+di(ya|ye|e)\b|जोड़\s+दि(या|ए|ये)|ऐड\s+कर\s+दि(या|ए|ये)|नोट\s+कर\s+लि(या|ए|ये)|कर\s+दि(या|ए|ये)",
    re.IGNORECASE)
FALSE_ADD_CORRECTION = (
    "[system check, not the retailer: your reply said {items} was added, but it is NOT in the order. That reply "
    "was not spoken. If the retailer asked for it, call add_or_update_line now; otherwise do not say it was added.]")
COMPLAINT_CORRECTION = (
    "[system check, not the retailer: the retailer reported a problem with an earlier order or delivery: \"{said}\". "
    "It has not been logged. Call log_complaint now (it also escalates), apologise briefly, give the complaint "
    "number, then gently ask about today's order. Do not push an order first.]")
DEVANAGARI_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")
GOODBYE = re.compile(r"dhanyavaad|dhanyawad|धन्यवाद|thank|நன்றி", re.IGNORECASE)


def speakable(text: str) -> str:
    """Prepare reply text for speech: remove markdown (bold, list markers, headings) and line breaks."""
    text = re.sub(r"[*_`#]{1,3}", "", text or "")
    text = re.sub(r"(?m)^\s*(?:[-•]|\d+[.)])\s+", "", text)          # list markers at line start
    text = re.sub(r"\s*\n+\s*", " ", text)
    text = re.sub(r"([?!।])(?=[^\s?!।\d])", r"\1 ", text)              # space after sentence punctuation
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
        # Hindi script for this call; voice calls use Devanagari, which Hindi TTS voices read more reliably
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
        self.silences = 0                       # consecutive turns without a response
        self._turn_deadline = float("inf")      # set per turn in _run_loop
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
        """Messages sent to the LLM. History is append-only so prompt caching stays valid on paid providers;
        free providers receive only the last N exchanges."""
        msgs = self.messages
        if provider == "anthropic":
            return msgs
        user_idx = [i for i, m in enumerate(msgs) if m["role"] == "user"]
        if len(user_idx) > config.HISTORY_TURNS_KEPT:
            msgs = msgs[user_idx[-config.HISTORY_TURNS_KEPT]:]
            user_idx = [i for i, m in enumerate(msgs) if m["role"] == "user"]
        last_user = user_idx[-1] if user_idx else 0
        out = []
        for i, m in enumerate(msgs):            # truncate tool results from earlier turns
            if m["role"] == "tool" and i < last_user and len(m["content"]) > config.OLD_TOOL_RESULT_CHARS:
                m = {**m, "content": m["content"][:config.OLD_TOOL_RESULT_CHARS] + "…(truncated)"}
            out.append(m)
        return out

    def _tools(self, provider: str) -> list[dict]:
        # Before identity is verified, free providers receive only the pre-verification tools (about half the
        # tokens). Anthropic always receives the full list so prompt caching stays valid.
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
        """Try the primary model, then each fallback model in order, for this request only."""
        last_exc: LLMError | None = None
        for llm in [self.llm, *self.fallbacks]:
            if time.perf_counter() > self._turn_deadline:      # do not keep the retailer waiting for minutes
                raise LLMError("timeout", f"turn time budget of {config.TURN_TIME_BUDGET_S:g} s used up")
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
        self._log({"event": "call_start", "retailer_id": s.retailer["retailer_id"], "dialled": s.contact_id,
                   "language": s.language,
                   "provider": getattr(self.llm, "provider", "?"), "model": getattr(self.llm, "model", "?")})
        if self.store.is_dnc(s.retailer["retailer_id"]):           # DNC is checked again at dial time
            s.ended, s.outcome = True, "blocked_dnc"
            self._log({"event": "call_blocked", "reason": "DNC"})
            return AgentTurn(text="", state=s.snapshot(), ended=True, error="Retailer is on the Do-Not-Call list.")
        self.messages.append({"role": "user", "content": KICKOFF})
        text = greeting(s.language, self.hindi_script, agent=config.AGENT_NAME, shop=s.retailer["name"])
        if text:
            self.messages.append({"role": "assistant", "content": text, "tool_calls": []})
            self.session.last_agent_text = text
            self._log({"event": "agent", "text": text, "templated": True})
            return AgentTurn(text=text, state=s.snapshot())
        return self._run_loop()                                     # no template for this language: the LLM writes the greeting

    def respond(self, retailer_text: str, stt_confidence: float | None = None) -> AgentTurn:
        """Process one retailer turn. `stt_confidence` (0-1) is set when the text came from speech recognition."""
        s = self.session
        if s.ended:
            return AgentTurn(text="", state=s.snapshot(), ended=True)
        said = retailer_text.strip()
        s.order.retailer_turns += 1
        if said:
            s.recent_utterances.append(said)
            # clear language switches are applied before the LLM runs (scenario CS05)
            switch = detect_switch(said, s.language, s.retailer["language"])
            if switch:
                self._log({"event": "language_switch", "from": s.language, "to": switch, "by": "code"})
                s.language = switch
        if not said:
            s.low_confidence_turn = False
            return self._silence()
        self.silences = 0
        content = said
        s.low_confidence_turn = stt_confidence is not None and stt_confidence < LOW_STT_CONFIDENCE
        if s.low_confidence_turn:                                                  # scenario CS18
            content += (f"\n[speech recognition unsure (confidence {stt_confidence:.2f}): do not add or change "
                        "any order line from this turn; ask the retailer to repeat the product and quantity]")
        # the state snapshot is stored with the message; history is not edited later
        self.messages.append({"role": "user", "content": f"{content}\n[state: {self._state_note()}]",
                              "display": content})
        self._log({"event": "retailer", "text": content, "stt_confidence": stt_confidence})
        return self._run_loop()

    def _silence(self) -> AgentTurn:
        """Handle a turn with no response (scenario CS22) without calling the LLM.

        The first silence gets a fixed re-prompt. A second consecutive silence ends the call and schedules
        a retry; a draft cart is never placed."""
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
        self.session.last_agent_text = text
        self._log({"event": "agent", "text": text, "templated": True})
        if s.ended:
            self._log({"event": "call_end", "outcome": s.outcome, "summary": "no response twice", "totals": self.totals})
        return AgentTurn(text=text, state=s.snapshot(), ended=s.ended)

    # ------------------------------------------------------------------ checks on the reply text
    @staticmethod
    def _numbers(text: str) -> set[str]:
        t = text.translate(DEVANAGARI_DIGITS)
        t = re.sub(r"(?<=\d),(?=\d)", "", t)                     # "2,112" -> "2112"
        return set(re.findall(r"\d+", t))

    def _note_spoken_readback(self, text: str) -> None:
        """Record a read-back when the reply itself states the whole cart.

        The model sometimes reads the order back in its own words instead of calling get_order_summary.
        If the reply contains every line (brand, pack size, quantity) and the total of the current cart,
        it counts as the read-back."""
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

    def _false_add_claims(self, text: str) -> list[str]:
        """Products a sentence says were added ("added", "jod diya", "नोट कर लिया") that are not in the cart.

        A product is identified by brand plus pack-size number in the same sentence; sentences without an
        "added" verb (questions, suggestions, read-backs) are not checked."""
        def pack_num(p) -> str:
            return (re.findall(r"\d+", p.pack_size) or [""])[0]

        in_cart = {(self.store.product(sku).brand.lower(), pack_num(self.store.product(sku)))
                   for sku in self.session.order.cart.lines}
        brands = {p.brand for p in self.store.products.values()}
        missing: list[str] = []
        for sentence in re.split(r"(?<=[.?!।;])\s+|\n", text or ""):
            if not ADDED_VERB.search(sentence):
                continue
            low, nums = sentence.lower(), self._numbers(sentence)
            for brand in brands:
                if brand.lower() not in low:
                    continue
                packs = {pack_num(p) for p in self.store.products.values() if p.brand == brand and pack_num(p) in nums}
                if packs and not any((brand.lower(), pk) in in_cart for pk in packs):
                    missing.append(f"{brand} {'/'.join(sorted(packs))}")
        return missing

    def _note_spoken_offers(self, text: str) -> None:
        """Count an offer of the brief's cross-sell or upsell product when it appears in the reply.

        Keeps the one-offer limit and offers.csv accurate when the model does not call record_offer."""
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
        """Line used when the LLM fails mid-turn before any reply text was produced."""
        order = self.session.order.confirmed_order
        if order:
            return self._line(ORDER_DONE_LINE, ref=order["order_id"][-4:])
        return self._line(HOLDING_LINE)

    def hangup(self) -> dict:
        """Handle a dropped call. An unconfirmed cart is never placed; a callback task keeps the draft."""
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
        self._turn_deadline = t0 + config.TURN_TIME_BUDGET_S
        had_order = bool(self.session.order.confirmed_order)
        spoken: list[str] = []
        trace: list[dict] = []
        usage = {"input_tokens": 0, "output_tokens": 0}
        error = self._rounds(spoken, trace, usage)

        # Some models emit tool arguments as plain text instead of a function call. That text is never
        # spoken; the model is asked once to retry with function calling.
        if TOOL_JSON.search(" ".join(spoken)):
            self._log({"event": "tool_json_as_text", "text": " ".join(spoken)[:300]})
            spoken.clear()
            self.messages.append({"role": "user", "content": TOOL_JSON_CORRECTION})
            error = self._rounds(spoken, trace, usage) or error
            if not spoken or TOOL_JSON.search(" ".join(spoken)):
                spoken[:] = [self._recovery_line()]

        # A reply that claims an order exists when none was created (e.g. with an invented order number) is
        # never spoken. The model is asked once to call confirm_order; otherwise a confirmation question is used.
        s = self.session
        if s.order.cart.lines and not s.order.confirmed_order and claims_order_placed(" ".join(spoken)):
            self._log({"event": "false_order_claim", "text": " ".join(spoken)[:300]})
            spoken.clear()
            if s.ended:                                  # undo an end_call from the same reply; nothing has been said yet
                s.ended, s.outcome = False, None
            self.messages.append({"role": "user", "content": FALSE_CLAIM_CORRECTION})
            error = self._rounds(spoken, trace, usage) or error
            if not s.order.confirmed_order and (not spoken or claims_order_placed(" ".join(spoken))):
                spoken[:] = [self._line(CONFIRM_ASK_LINE)]
                s.ended, s.outcome = False, None

        # A complaint about an earlier order must always be recorded (scenario CS06). If the model does not
        # log it, it is asked once; if it still does not, the complaint is logged here.
        said = s.recent_utterances[-1] if s.recent_utterances else ""
        category = complaint_category(said)
        if category and s.identity == "confirmed" and not any(t["kind"] == "complaint" for t in s.tasks):
            self._log({"event": "complaint_not_logged", "text": said[:200]})
            spoken.clear()
            self.messages.append({"role": "user", "content": COMPLAINT_CORRECTION.format(said=said)})
            error = self._rounds(spoken, trace, usage) or error
            if not any(t["kind"] == "complaint" for t in s.tasks):
                res = execute_tool(s, "log_complaint", {"category": category, "details": said})
                trace.append({"tool": "log_complaint", "args": {"category": category, "details": said},
                              "result": res, "ms": 0})
                self._log({"event": "complaint_logged_by_code", "result": res})
                spoken[:] = [self._line(COMPLAINT_LOGGED_LINE, ref=res.get("complaint_id", ""))]

        # A reply must not say an item was added when it is not in the cart (e.g. "I have added 5 Saffola Gold"
        # without a tool call). The model is asked once to add it or stop claiming it; otherwise it asks again.
        false_adds = self._false_add_claims(" ".join(spoken))
        if false_adds:
            self._log({"event": "false_add_claim", "items": false_adds, "text": " ".join(spoken)[:300]})
            spoken.clear()
            self.messages.append({"role": "user", "content": FALSE_ADD_CORRECTION.format(items=", ".join(false_adds))})
            error = self._rounds(spoken, trace, usage) or error
            if not spoken or self._false_add_claims(" ".join(spoken)):
                spoken[:] = [self._line(ASK_AGAIN_LINE)]

        text = speakable(" ".join(spoken))
        order = self.session.order.confirmed_order
        if order and not had_order:
            # order placed in this turn: the reply must include the order reference
            if order["order_id"][-4:] not in text:
                done = self._line(ORDER_DONE_LINE, ref=order["order_id"][-4:])
                text = done if text in ("", self._line(CLOSING_LINE)) else f"{done} {text}"
            # end the call after the order unless the reply asks the retailer something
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
        self.session.last_agent_text = text
        self._log({"event": "agent", "text": text, "latency_ms": latency})
        if self.session.ended:
            self._log({"event": "call_end", "outcome": self.session.outcome, "summary": self.session.summary,
                       "totals": self.totals})
        return AgentTurn(text=text, tool_trace=trace, state=self.session.snapshot(), ended=self.session.ended,
                         latency_ms=latency, usage=usage, error=error)

    def _rounds(self, spoken: list[str], trace: list[dict], usage: dict) -> str | None:
        """Run model/tool rounds for one turn. Appends reply text to `spoken`; returns an error message or None."""
        error = None
        for _ in range(config.MAX_TOOL_ROUNDS_PER_TURN):
            try:
                reply = self._chat()
            except LLMError as exc:
                if exc.kind == "auth":
                    raise
                error = str(exc)[:300]
                self._log({"event": "llm_error", "kind": exc.kind, "message": error})
                if not spoken:                  # keep reply text already produced in this turn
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
