"""Tools available to the LLM; the only interface between the model and the business logic.

Tool definitions are provider-neutral (name, description, JSON-schema parameters) and are converted
per provider in llm.py. Every handler returns a JSON-serialisable dict with an "ok" flag.
"""
from __future__ import annotations

import re
import time
import uuid
from datetime import datetime, time as dtime
from typing import Any, Callable

from app import config, oms_mock, records
from app.catalogue import CASE_WORDS, DOZEN_WORDS, _tokens, agent_offered, mentions_pieces, names_brand, retailer_named, vague_without_number
from app.catalogue import search_products as _search
from app.data_store import DataStore
from app.language import LANGUAGES, confirms_identity
from app.order_state import OrderSession, is_negative
from app.recommender import build_call_brief, substitutes
from app.timeparse import parse_callback_time, window_start

# box/case words in Indian scripts (Latin-script words are in catalogue.CASE_WORDS)
CASE_WORDS_NATIVE = ("बॉक्स", "डिब्बा", "डब्बा", "पेटी", "केस", "பெட்டி", "బాక్స్", "ಬಾಕ್ಸ್", "പെട്ടി", "બોક્સ")


def mentions_case(utterances: list[str]) -> bool:
    for u in utterances:
        if set(_tokens(u)) & CASE_WORDS or any(w in u for w in CASE_WORDS_NATIVE):
            return True
    return False
OUTCOMES = ["order_placed", "callback", "declined", "escalated", "wrong_person", "dnc", "no_order_insight",
            "no_response"]


class CallSession:
    """State shared by the tools during one call."""

    def __init__(self, store: DataStore, retailer_id: str, call_id: str | None = None):
        self.store = store
        self.retailer = store.retailer(retailer_id)
        self.call_id = call_id or f"CALL-{uuid.uuid4().hex[:8]}"
        self.language = self.retailer["language"]
        self.identity = "unverified"            # unverified | confirmed | wrong_person
        self.order = OrderSession(store, retailer_id, self.call_id)
        self.offers = {"cross_sell": 0, "upsell": 0}
        self.offered_skus: set[str] = set()
        self.answered_offers: set[str] = set()   # offers with an accepted/declined row in offers.csv
        self.clarify_failures: dict[str, int] = {}
        self.recent_utterances: list[str] = []  # retailer utterances, used by the box-unit check
        self.low_confidence_turn = False         # set by the agent when speech recognition was unsure
        self.last_agent_text = ""                # the agent's previous reply (what it offered)
        self.contact_id = self.retailer["contact_id"]  # the number dialled (Synthetic_Contact_ID)
        self.tasks: list[dict] = []
        self.insights: list[dict] = []
        self.outcome: str | None = None
        self.summary: str = ""
        self.ended = False
        self.brief = build_call_brief(store, retailer_id)
        # simulated call time: start of the retailer's preferred window on the simulation date
        self.now = datetime.combine(config.SIM_DATE, dtime(window_start(self.retailer["calling_window"]), 10)
                                    ).astimezone()

    def task_row(self, kind: str, **fields) -> dict:
        row = {"task_id": f"{kind[:3].upper()}-{uuid.uuid4().hex[:6]}",
               "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
               "call_id": self.call_id, "retailer_id": self.retailer["retailer_id"],
               "retailer_name": self.retailer["name"], **fields}
        records.write_task(kind, row)
        self.tasks.append({"kind": kind, **row})
        return row

    def snapshot(self) -> dict:
        cart = self.order.cart
        return {"call_id": self.call_id, "retailer_id": self.retailer["retailer_id"], "language": self.language,
                "identity": self.identity, "ended": self.ended, "outcome": self.outcome,
                "cart": [{"sku_id": l.sku_id, "product": f"{l.product} {l.pack_size}", "qty": l.qty_units,
                          "value_inr": l.line_value_inr, "source": l.source} for l in cart.lines.values()],
                "cart_total_inr": cart.total, "cart_version": cart.version,
                "readback_current": cart.readback_version == cart.version and bool(cart.lines),
                "order_id": (self.order.confirmed_order or {}).get("order_id"),
                "tasks": [{k: t[k] for k in ("kind", "task_id")} for t in self.tasks]}


# --------------------------------------------------------------------------- tool definitions
def _obj(props: dict, required: list[str]) -> dict:
    return {"type": "object", "properties": props, "required": required, "additionalProperties": False}


S = {"type": "string"}
TOOL_DEFS: list[dict] = [
    {"name": "verify_identity",
     "description": "Record if the person is the named shop's owner/manager. 'confirmed' unlocks the call brief.",
     "parameters": _obj({"status": {"type": "string", "enum": ["confirmed", "wrong_person", "unsure"]},
                         "owner_name": S}, ["status"])},
    {"name": "search_products",
     "description": "Find catalogue products from the retailer's words (in English, e.g. 'Parachute small bottle').",
     "parameters": _obj({"query": S}, ["query"])},
    {"name": "check_inventory", "description": "Distributor stock for one SKU (+ alternatives if out of stock).",
     "parameters": _obj({"sku_id": S}, ["sku_id"])},
    {"name": "add_or_update_line",
     "description": "SET the quantity of one SKU in the order. unit: piece|dozen|litre|kg|box. For box pass "
                    "pieces_per_box only if the retailer said it.",
     "parameters": _obj({"sku_id": S, "quantity": {"type": "number"}, "unit": S,
                         "source": {"type": "string", "enum": ["requested", "replenishment", "cross_sell", "upsell",
                                                               "substitute"]},
                         "pieces_per_box": {"type": "integer"}}, ["sku_id", "quantity"])},
    {"name": "remove_line", "description": "Remove one SKU from the order.", "parameters": _obj({"sku_id": S}, ["sku_id"])},
    {"name": "get_order_summary", "description": "Full order + total to read back (required before confirm_order).",
     "parameters": _obj({}, [])},
    {"name": "confirm_order", "description": "Place the order after the retailer said yes to the full read-back.",
     "parameters": _obj({"retailer_utterance": S}, ["retailer_utterance"])},
    {"name": "record_offer", "description": "Record the answer to a cross_sell/upsell offer (max 1 each per call).",
     "parameters": _obj({"offer_type": {"type": "string", "enum": ["cross_sell", "upsell"]}, "sku_id": S,
                         "response": {"type": "string", "enum": ["accepted", "declined"]}, "reason": S},
                        ["offer_type", "sku_id", "response"])},
    {"name": "schedule_callback", "description": "Create a callback. when_text = retailer's words ('after 5 PM'). "
                                             "If they want a PERSON, use escalate_to_human instead.",
     "parameters": _obj({"when_text": S, "reason": S}, ["when_text"])},
    {"name": "log_complaint", "description": "Record a complaint about a past order/product (auto-escalates).",
     "parameters": _obj({"category": {"type": "string", "enum": ["wrong_quantity", "wrong_product", "damaged",
                                                                 "delivery_delay", "quality", "billing", "other"]},
                         "details": S, "reference": S}, ["category", "details"])},
    {"name": "escalate_to_human", "description": "Hand over to a human sales colleague.",
     "parameters": _obj({"reason": {"type": "string", "enum": ["human_requested", "discount_or_scheme", "credit",
                                                               "complaint", "misunderstanding", "angry", "other"]},
                         "urgency": {"type": "string", "enum": ["normal", "urgent"]}, "details": S}, ["reason"])},
    {"name": "set_do_not_call", "description": "Retailer asked not to be called again.",
     "parameters": _obj({"reason": S}, [])},
    {"name": "log_market_insight", "description": "Record competitor promotion/price or a demand signal.",
     "parameters": _obj({"insight_type": {"type": "string", "enum": ["competitor_promotion", "competitor_price",
                                                                     "demand_signal", "stock_situation", "other"]},
                         "brand": S, "details": S}, ["insight_type", "details"])},
    {"name": "set_language", "description": "Switch language when the retailer switches. The order is kept.",
     "parameters": _obj({"language": {"type": "string", "enum": LANGUAGES}}, ["language"])},
    {"name": "end_call", "description": "End the call (after your closing line).",
     "parameters": _obj({"outcome": {"type": "string", "enum": OUTCOMES}, "summary": S}, ["outcome"])},
]

PRE_VERIFY_TOOLS = {"verify_identity", "schedule_callback", "set_do_not_call", "escalate_to_human", "set_language",
                    "end_call"}
PRE_VERIFY_TOOL_DEFS = [t for t in TOOL_DEFS if t["name"] in PRE_VERIFY_TOOLS]

ORDER_CHANGING = {"add_or_update_line", "remove_line", "confirm_order"}
NEEDS_IDENTITY = {"add_or_update_line", "remove_line", "get_order_summary", "confirm_order", "record_offer",
                  "log_complaint"}


# --------------------------------------------------------------------------- handlers
def _verify_identity(s: CallSession, status: str, owner_name: str = "") -> dict:
    # The call was placed to this shop's own number (s.contact_id); the person must also say yes to the shop
    # name before any history is revealed. "hello?" or talk about stock alone is not a confirmation.
    if status == "confirmed" and s.recent_utterances and not confirms_identity(s.recent_utterances[-1],
                                                                                s.retailer["name"]):
        return {"ok": False, "error": "identity_unclear",
                "message": (f"They have not confirmed this is {s.retailer['name']}. Ask once, briefly: is this "
                            f"{s.retailer['name']}? Reveal nothing about the shop until they say yes.")}
    s.identity = status
    if status == "wrong_person":
        s.outcome = "wrong_person"          # kept if the call is dropped afterwards
    elif s.outcome == "wrong_person":
        s.outcome = None                    # identity confirmed after an earlier wrong_person
    if status == "confirmed":
        # the brief is added to the system prompt from now on rather than returned here (saves tokens)
        out = {"ok": True, "instruction": "Verified. The CALL BRIEF is now in your instructions. Ask for 2 "
                                          "minutes. Then go ONE item per turn: start with the first replenish "
                                          "item only (what they took last time + suggested_qty) in one short "
                                          "sentence, and wait for the answer before the next item."}
        if owner_name:
            out["owner_name"] = owner_name
        return out
    if status == "wrong_person":
        return {"ok": True, "instruction": "Do NOT share any shop details or history. Apologise briefly, optionally "
                                           "ask when the owner is available, and end the call."}
    return {"ok": True, "instruction": "Politely confirm you are speaking with the named shop before going on."}


def _search_products(s: CallSession, query: str) -> dict:
    res = _search(s.store, query)
    dist = s.retailer["distributor_id"]
    for c in res["candidates"]:
        c["available"] = s.store.available(dist, c["sku_id"])
    return {"ok": True, **res}


def _check_inventory(s: CallSession, sku_id: str) -> dict:
    p = s.store.product(sku_id)
    if not p:
        return {"ok": False, "error": "unknown_sku", "message": "Use search_products to find the SKU."}
    dist = s.retailer["distributor_id"]
    avail = s.store.available(dist, p.sku_id)
    out = {"ok": True, "sku_id": p.sku_id, "product": p.label, "available": avail,
           "status": s.store.stock_label(dist, p.sku_id), "price_inr": p.price, "mrp_inr": p.mrp}
    if avail == 0:
        out["alternatives"] = substitutes(s.store, dist, p.sku_id)
    return out


_PACK_UNIT = re.compile(r"^\s*(ml|l|ltr|litre|liter|lit|g|gm|gram|grams|kg|एमएल|मल|मिली|लीटर|ली|ग्राम|किलो)\b")
_REFUSAL = re.compile(r"\b(nahi|nahin|nai)\s+(chahiye|chaiye|lena|bhejo|bhejna)\b|\bmat\b|\babhi\s+nahi\b|\bdon'?t\b"
                      r"|नहीं\s+(चाहिए|लेना|भेजो|भेजना)|नही\s+(चाहिए|लेना)|मत\b|अभी\s+नहीं", re.IGNORECASE)


def stated_quantities(text: str, product=None) -> set[int]:
    """Whole numbers the retailer said as quantities: pack sizes ("500 ml", "1 लीटर") and the product's own
    pack number are left out."""
    t = (text or "").translate(str.maketrans("०१२३४५६७८९", "0123456789"))
    pack = (re.findall(r"\d+", product.pack_size) or [""])[0] if product else ""
    out = set()
    for m in re.finditer(r"\d+", t):
        if _PACK_UNIT.match(t[m.end():]) or m.group() == pack:
            continue
        out.add(int(m.group()))
    return out


_CLOCK = re.compile(r"\b\d{1,2}[:.]\d{2}\b")


def _mentions_dozen(text: str) -> bool:
    low = (text or "").lower()
    return "दर्जन" in low or any(w in low for w in DOZEN_WORDS)


def _retailer_consented(s: CallSession, product, quantity: float | None = None) -> bool:
    """A NEW line needs the retailer's consent: they named the product in their last two turns, or the agent's
    previous reply offered it and the retailer did not say no. A "no" that gives another number ("nahi, 10
    bhejo" after "19 bhej doon?") is a counter-offer, so it counts as consent for that number. Without live
    retailer speech (direct tool calls) there is nothing to check against."""
    if not s.recent_utterances:
        return True
    if any(retailer_named(s.store, u, product) for u in s.recent_utterances[-2:]):
        return True
    if not agent_offered(s.last_agent_text, product):
        return False
    last = s.recent_utterances[-1]
    if not is_negative(last):
        return True
    # exactly one number: "nahi, 10 piece" answers the offer; "10 nahi, 15 kar do" corrects an earlier line
    said = stated_quantities(last, product)
    counter = (quantity is not None and float(quantity).is_integer() and said == {int(quantity)})
    return counter and not _REFUSAL.search(last)


def _add_or_update_line(s: CallSession, sku_id: str, quantity: float, unit: str = "piece",
                        source: str = "requested", pieces_per_box: int | None = None) -> dict:
    product = s.store.product(sku_id)
    # Only items the retailer asked for or agreed to can enter the order; a suggestion is asked first.
    if product and product.sku_id not in s.order.cart.lines and not _retailer_consented(s, product, quantity):
        return {"ok": False, "error": "needs_retailer_consent",
                "message": (f"The retailer has not asked for {product.label} or agreed to it. Ask first (one short "
                            "question) and add it only after they say yes.")}
    # After a box order, a later change such as "20 nahi, 15 kar do" refers to pieces. A box unit is
    # accepted only if the retailer mentioned boxes in the last two turns.
    if (unit or "").strip().lower() in CASE_WORDS and s.recent_utterances and not mentions_case(
            s.recent_utterances[-2:]):
        return {"ok": False, "error": "unit_not_said",
                "message": (f"The retailer did not say box/case just now (they said: '{s.recent_utterances[-1]}'). "
                            "Use unit=piece for this quantity unless they clearly say boxes.")}
    last = s.recent_utterances[-1] if s.recent_utterances else ""
    u = (unit or "piece").strip().lower()
    # The retailer said one number and the model wants to add fewer (typically "only 19 in stock"): the
    # smaller quantity needs the retailer's yes first; the model must not answer on the retailer's behalf.
    said = stated_quantities(last, product) if product else set()
    if (product and len(said) == 1 and u in ("piece", "pieces", "pc", "pcs") and float(quantity).is_integer()
            and int(quantity) < next(iter(said)) and not mentions_case([last])):
        asked = next(iter(said))
        return {"ok": False, "error": "needs_retailer_consent",
                "message": (f"The retailer asked for {asked}, not {int(quantity)}. If stock is short, say how many are "
                            f"available and ask if they will take that many; add it only after they say yes.")}
    # The retailer said numbers but not this one ("मुझे 11:30 चाहिए" after "10 bhej doon?"): a misheard
    # quantity must not turn into a yes to the suggestion. Dozens, boxes and numbers for another named
    # product are left to the checks below.
    if (product and said and float(quantity).is_integer() and int(quantity) not in said
            and not mentions_case([last]) and not _mentions_dozen(last)
            and not any(names_brand(last, p) for p in s.store.products.values() if p.brand != product.brand)):
        clock = " Speech recognition may have turned the number into a clock time." if _CLOCK.search(last) else ""
        return {"ok": False, "error": "needs_clarification",
                "message": (f"The retailer said '{last}', which does not contain {int(quantity)}.{clock} Ask them once "
                            f"how many pieces of {product.label} they want; do not choose the number yourself.")}
    # "10 box bhej do" must not become 10 pieces: while the retailer talks in boxes without stating pieces,
    # a piece quantity is refused until the box size is known.
    if last and u not in CASE_WORDS and mentions_case([last]) and not mentions_pieces(last):
        return {"ok": False, "error": "needs_clarification",
                "message": ("The retailer ordered in boxes and the box size is not in the data. Ask how many pieces "
                            "are in one box (then pass unit=box and pieces_per_box), or ask for the total pieces.")}
    # "thoda zyada" gives no number; the model must not choose one
    if last and source not in ("cross_sell", "upsell") and vague_without_number(last):
        return {"ok": False, "error": "needs_clarification",
                "message": (f"The retailer gave no exact number ('{last}'). Ask for one number of pieces; "
                            "do not choose it yourself.")}
    res = s.order.add_or_update_line(sku_id, quantity, unit or "piece", source or "requested", pieces_per_box)
    key = str(sku_id).upper()
    if res.get("error") == "needs_clarification":
        s.clarify_failures[key] = s.clarify_failures.get(key, 0) + 1
        if s.clarify_failures[key] >= config.MAX_CLARIFICATION_FAILURES:
            res["escalation_hint"] = ("Clarification has failed twice for this item. Offer a call back from a sales "
                                      "colleague (escalate_to_human reason=misunderstanding).")
    elif res.get("ok"):
        s.clarify_failures.pop(key, None)
        if source in ("cross_sell", "upsell") and key not in s.offered_skus:
            s.offers[source] += 1
            s.offered_skus.add(key)
        # an offered product that enters the order is an accepted offer: the learning loop needs that answer
        answered = getattr(s, "answered_offers", set())
        if key in s.offered_skus and key not in answered:
            kind = source if source in ("cross_sell", "upsell") else _offer_kind(s, key)
            if kind:
                answered.add(key); s.answered_offers = answered
                s.task_row("offer", offer_type=kind, sku_id=key, response="accepted", reason="added to the order")
    return res


def _offer_kind(s: CallSession, sku: str) -> str | None:
    if (s.brief.get("cross_sell") or {}).get("sku_id") == sku:
        return "cross_sell"
    if (s.brief.get("upsell") or {}).get("to_sku") == sku:
        return "upsell"
    return None


def _record_offer(s: CallSession, offer_type: str, sku_id: str, response: str, reason: str = "") -> dict:
    key = str(sku_id).upper()
    if key not in s.offered_skus:
        limit = config.MAX_CROSS_SELL_OFFERS if offer_type == "cross_sell" else config.MAX_UPSELL_OFFERS
        if s.offers[offer_type] >= limit:
            return {"ok": False, "error": "offer_limit_reached",
                    "message": f"Only {limit} {offer_type} offer per call. Do not make more offers."}
        s.offers[offer_type] += 1
        s.offered_skus.add(key)
    answered = getattr(s, "answered_offers", set())
    if response in ("accepted", "declined"):
        if key in answered:            # already counted (e.g. accepted when it was added to the order)
            return {"ok": True, "message": "Already recorded."}
        answered.add(key); s.answered_offers = answered
    s.task_row("offer", offer_type=offer_type, sku_id=key, response=response, reason=reason)
    return {"ok": True, "message": "Recorded. Do not repeat this offer." if response == "declined" else "Recorded."}


def _confirm_order(s: CallSession, retailer_utterance: str) -> dict:
    res = s.order.confirm(retailer_utterance)
    if not res.get("ok") or res.get("already_confirmed"):
        return res
    order = res["order"]
    sync = {"status": "FAILED", "attempts": 0}
    for attempt in range(1, 4):                         # idempotent, so retries are safe
        sync = oms_mock.submit_order(order)
        sync["attempts"] = attempt
        if sync.get("http_status") in (200, 201):
            break
        time.sleep(0.2 * attempt)
    order["oms_sync"] = {k: sync.get(k) for k in ("status", "oms_ref", "attempts")}
    order["notification"] = records.write_message(order)      # WhatsApp summary (simulated)
    records.write_order(order)
    if res.get("hold_for_review"):
        s.task_row("escalation", reason="order_value_review", urgency="normal", sla_hours=2,
                   details=f"{order['order_id']} total Rs {order['total_value_inr']}")
    s.outcome = "order_placed"
    return {"ok": True, "order_id": order["order_id"], "short_ref": order["order_id"][-4:],
            "total_inr": order["total_value_inr"], "status": order["confirmation"]["status"],
            "oms": order["oms_sync"],
            "instruction": "Thank the retailer, give the short order number, say the summary has been sent on WhatsApp, "
                           "then end_call."}


HUMAN_REQUEST = re.compile(
    r"\b(insaan|insan|human|real\s+person|kisi\s+(aur|aadmi|banda|insaan)|aadmi\s+se|sales\s*(wale|wala|team|person|man)"
    r"|salesman|manager|supervisor|agent\s+se|person\s+se)\b|इंसान|किसी\s+(और|आदमी)|आदमी\s+से|सेल्स\s*(वाले|वाला|टीम)"
    r"|मैनेजर", re.IGNORECASE)


def _schedule_callback(s: CallSession, when_text: str, reason: str = "") -> dict:
    parsed = parse_callback_time(when_text, s.now, s.retailer["calling_window"])
    row = s.task_row("callback", callback_at=parsed["callback_at"], requested_text=when_text, reason=reason)
    s.outcome = s.outcome or "callback"
    out = {"ok": True, "task_id": row["task_id"], "callback_at": parsed["callback_at"], "note": parsed["note"],
           "instruction": "Confirm the day and time back to the retailer in one short sentence."}
    # "Sales wale ko call karne bolo" asks for a person, not just a later call: a human must own it
    last = s.recent_utterances[-1] if s.recent_utterances else ""
    if (HUMAN_REQUEST.search(last) or "human" in (reason or "").lower()) and not any(
            t["kind"] == "escalation" for t in s.tasks):
        esc = _escalate(s, "human_requested", "normal", f"asked for a person: {last[:160]}")
        out.update(escalation_id=esc["ticket_id"], sla_hours=esc["sla_hours"],
                   instruction=f"A sales colleague will call back within {esc['sla_hours']} hours; say so in one "
                               "short sentence.")
    return out


def _escalate(s: CallSession, reason: str, urgency: str = "normal", details: str = "") -> dict:
    sla = 1 if urgency == "urgent" else {"discount_or_scheme": 24, "credit": 24}.get(reason, 4)
    row = s.task_row("escalation", reason=reason, urgency=urgency, sla_hours=sla, details=details)
    if s.outcome != "order_placed":
        s.outcome = "escalated"
    return {"ok": True, "ticket_id": row["task_id"], "sla_hours": sla,
            "instruction": f"Tell the retailer a sales colleague will call back within {sla} hours. Do not "
                           "promise anything else."}


def _log_complaint(s: CallSession, category: str, details: str, reference: str = "") -> dict:
    esc = _escalate(s, "complaint", "normal", f"{category}: {details}")
    row = s.task_row("complaint", category=category, details=details, reference=reference,
                     escalation_id=esc["ticket_id"])
    return {"ok": True, "complaint_id": row["task_id"], "escalation_id": esc["ticket_id"],
            "instruction": "Apologise, give the complaint number, say the distributor team will resolve it, then "
                           "gently ask whether they still want to place today's order."}


def _set_dnc(s: CallSession, reason: str = "") -> dict:
    s.store.add_runtime_dnc(s.retailer["retailer_id"])
    s.task_row("dnc", reason=reason or "retailer request")
    s.outcome = "dnc"
    return {"ok": True, "instruction": "Confirm they will not be called again, thank them and end_call."}


def _log_insight(s: CallSession, insight_type: str, details: str, brand: str = "") -> dict:
    row = s.task_row("insight", insight_type=insight_type, brand=brand, details=details)
    s.insights.append(row)
    return {"ok": True, "instruction": "Acknowledge briefly. Do not push an order if they are stocked."}


def _set_language(s: CallSession, language: str) -> dict:
    s.language = language
    return {"ok": True, "language": language,
            "instruction": f"From now on reply only in {language}. Keep the order exactly as it is."}


def _end_call(s: CallSession, outcome: str, summary: str = "") -> dict:
    if not s.order.confirmed_order and outcome == "order_placed":
        # only confirm_order creates an order; keep the draft as a callback task
        outcome = "callback" if s.order.cart.lines else "declined"
        if s.order.cart.lines:
            s.task_row("callback", callback_at="", requested_text="call ended before confirmation",
                       reason="draft order not confirmed")
    s.ended = True
    s.outcome = "order_placed" if s.order.confirmed_order else outcome
    s.summary = summary
    return {"ok": True, "outcome": s.outcome}


HANDLERS: dict[str, Callable[..., dict]] = {
    "verify_identity": _verify_identity, "search_products": _search_products, "check_inventory": _check_inventory,
    "add_or_update_line": _add_or_update_line, "remove_line": lambda s, sku_id: s.order.remove_line(sku_id),
    "get_order_summary": lambda s: s.order.summary(), "confirm_order": _confirm_order,
    "record_offer": _record_offer, "schedule_callback": _schedule_callback, "log_complaint": _log_complaint,
    "escalate_to_human": _escalate, "set_do_not_call": _set_dnc, "log_market_insight": _log_insight,
    "set_language": _set_language, "end_call": _end_call,
}


def execute_tool(session: CallSession, name: str, args: dict[str, Any] | None) -> dict:
    """Run one tool call safely: unknown tools, bad arguments and exceptions become error results."""
    args = dict(args or {})
    if name not in HANDLERS:
        return {"ok": False, "error": "unknown_tool", "message": f"No tool named {name}."}
    if name in NEEDS_IDENTITY and session.identity != "confirmed":
        return {"ok": False, "error": "identity_not_verified",
                "message": "Confirm you are speaking with the shop owner/manager first (verify_identity)."}
    if name in ORDER_CHANGING and session.low_confidence_turn:          # scenario CS18
        return {"ok": False, "error": "unclear_speech",
                "message": ("Speech recognition was unsure on this turn. Do not change or confirm the order; "
                            "ask the retailer to repeat the product and quantity.")}
    allowed = TOOL_DEFS_BY_NAME[name]["parameters"]["properties"].keys()
    clean = {k: v for k, v in args.items() if k in allowed and v is not None}
    try:
        return HANDLERS[name](session, **clean)
    except TypeError as exc:
        return {"ok": False, "error": "bad_arguments", "message": str(exc)}
    except Exception as exc:  # a failing tool must not end the call
        return {"ok": False, "error": "tool_failed", "message": f"{type(exc).__name__}: {exc}"}


TOOL_DEFS_BY_NAME = {t["name"]: t for t in TOOL_DEFS}
