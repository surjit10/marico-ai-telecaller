"""Order state machine: cart, validation and the read-back/confirmation gate.

Rules enforced here rather than in the prompt:
  * only catalogue SKUs; line value = Distributor_Billing_Price_INR x quantity
  * quantity is a whole number >= MOQ and <= distributor stock (net of reservations)
  * out-of-stock SKUs cannot be added
  * an order can be confirmed only after a read-back of the current cart version; any change
    after the read-back requires a new one
  * confirmation reserves stock atomically; orders above 4x the typical value are held for review
"""
from __future__ import annotations

import re
import threading
from dataclasses import asdict, dataclass, field
from datetime import datetime

from app import config
from app.catalogue import normalise_quantity
from app.data_store import DataStore
from app.recommender import substitutes

NEGATIVE_WORDS = {"nahi", "nahin", "nai", "no", "mat", "ruko", "ruk", "wait", "illa", "illai", "vendam",
                  "venda", "nako", "cancel", "galat", "wrong", "beda", "vendaam"}
_ID_LOCK = threading.Lock()
_ISSUED_IDS: set[str] = set()      # order IDs handed out in this process (two calls can confirm at once)


def next_order_id(retailer_id: str) -> str:
    """ORD-<date>-<retailer>-<seq>, unique across concurrent calls in this process and across saved orders."""
    prefix = f"ORD-{config.SIM_DATE:%Y%m%d}-{retailer_id}-"
    with _ID_LOCK:
        seq = len(list(config.ORDERS_DIR.glob(f"{prefix}*.json"))) + 1
        while (f"{config.ORDERS_DIR}|{prefix}{seq:04d}" in _ISSUED_IDS
               or (config.ORDERS_DIR / f"{prefix}{seq:04d}.json").exists()):
            seq += 1
        _ISSUED_IDS.add(f"{config.ORDERS_DIR}|{prefix}{seq:04d}")
        return f"{prefix}{seq:04d}"


VALID_SOURCES = {"requested", "replenishment", "cross_sell", "upsell", "substitute"}


# "no / wait / wrong" in Indian scripts (speech recognition writes these languages in their own script)
NEGATIVE_WORDS_NATIVE = {"नहीं", "नही", "मत", "रुको", "रुकिए", "गलत", "कैंसल", "नको", "नाही", "थांबा",
                         "இல்லை", "வேண்டாம்", "வேணாம்", "நில்லுங்க", "ના", "નહીં", "નથી", "ખોટું", "వద్దు", "కాదు",
                         "ఆగండి", "ಬೇಡ", "ಇಲ್ಲ", "ನಿಲ್ಲಿ", "വേണ്ട", "ഇല്ല", "നിർത്തൂ", "না", "নাহ", "নহয়", "ନା", "ନାହିଁ"}


# A "yes" that also asks for a change ("haan, lekin Saffola hata do") is not a confirmation of the order as read.
CHANGE_CUES = re.compile(
    r"\b(lekin|magar|but|except|however|instead|remove|hata|hatao|hata\s+do|nikal|nikaalo|kam\s+kar|zyada\s+kar|"
    r"badal|change|jagah|replace|minus|plus|add\s+(karo|kar\s+do)|aur\s+bhi|also\s+add)\b"
    r"|लेकिन|मगर|हटा|निकाल|बदल|की\s+जगह|कम\s+कर|ज़्यादा\s+कर|ज्यादा\s+कर|और\s+भी|ஆனா|ஆனால்|மாத்த|மாற்ற|நீக்க"
    r"|પણ\s|કાઢી|બદલ|पण\s|काढ|बदला|కానీ|తీసేయ|ಆದರೆ|ತೆಗೆ|പക്ഷേ|മാറ്റ|কিন্তু|বাদ\s+দি|କିନ୍ତୁ|কিন্তু",
    re.IGNORECASE)


def requests_change(utterance: str) -> bool:
    """True if the reply asks for a change: a change word, or a quantity (a bare confirmation has no number)."""
    text = utterance or ""
    return bool(CHANGE_CUES.search(text) or re.search(r"[0-9०-९]", text))


def is_negative(utterance: str) -> bool:
    low = utterance.lower()
    toks = set(re.findall(r"[a-z]+", low))
    native = {t.strip(".,!?।") for t in low.split()}
    return bool(toks & NEGATIVE_WORDS or native & NEGATIVE_WORDS_NATIVE)


@dataclass
class OrderLine:
    sku_id: str
    product: str
    pack_size: str
    qty_units: int
    unit: str
    unit_price_inr: int
    line_value_inr: int
    source: str
    note: str = ""


@dataclass
class Cart:
    lines: dict[str, OrderLine] = field(default_factory=dict)
    version: int = 0
    readback_version: int | None = None

    @property
    def total(self) -> int:
        return sum(line.line_value_inr for line in self.lines.values())


class OrderSession:
    def __init__(self, store: DataStore, retailer_id: str, call_id: str):
        self.store = store
        self.retailer = store.retailer(retailer_id)
        self.call_id = call_id
        self.cart = Cart()
        self.confirmed_order: dict | None = None
        self.retailer_turns = 0          # incremented each time the retailer speaks
        self.readback_turn: int | None = None
        self.basket_checked = False      # the "anything else running low?" question is asked at most once

    @property
    def distributor_id(self) -> str:
        return self.retailer["distributor_id"]

    # ----------------------------------------------------------------- mutations
    def add_or_update_line(self, sku_id: str, quantity: float, unit: str = "piece",
                           source: str = "requested", pieces_per_box: int | None = None) -> dict:
        if self.confirmed_order:
            return {"ok": False, "error": "order_already_confirmed",
                    "message": "This order is already placed. Start a new call for changes."}
        product = self.store.product(sku_id)
        if product is None:
            return {"ok": False, "error": "unknown_sku",
                    "message": f"{sku_id} is not in the catalogue. Use search_products first."}
        norm = normalise_quantity(product, quantity, unit, pieces_per_box)
        if not norm["ok"]:
            return {"ok": False, "error": "needs_clarification", **norm}
        units = norm["units"]
        if units < product.moq:
            return {"ok": False, "error": "below_moq", "message": f"Minimum order is {product.moq}."}
        available = self.store.available(self.distributor_id, product.sku_id)
        if available == 0:
            return {"ok": False, "error": "out_of_stock",
                    "message": f"{product.label} is out of stock at the distributor. Do not add it. "
                               "Offer one alternative if relevant, without pressure.",
                    "alternatives": substitutes(self.store, self.distributor_id, product.sku_id)}
        if units > available:
            out = {"ok": False, "error": "exceeds_stock", "available": available, "requested": units,
                   "message": f"Only {available} pieces of {product.label} are available. Tell the retailer and "
                              f"ask whether to take {available} now."}
            if norm.get("pieces_per_box"):          # quantity given in boxes: report box counts
                ppb = norm["pieces_per_box"]
                out["pieces_per_box"] = ppb
                out["available_full_boxes"] = available // ppb
                out["message"] = (f"Only {available} pieces of {product.label} are available = "
                                  f"{available // ppb} full boxes of {ppb}. Use these numbers exactly; ask whether "
                                  f"to send {available // ppb} boxes ({available // ppb * ppb} pieces) now.")
            return out
        src = source if source in VALID_SOURCES else "requested"
        self.cart.lines[product.sku_id] = OrderLine(
            sku_id=product.sku_id, product=product.name, pack_size=product.pack_size, qty_units=units,
            unit=product.selling_unit, unit_price_inr=product.price, line_value_inr=units * product.price,
            source=src, note=norm.get("note", ""))
        self.cart.version += 1
        return {"ok": True, "line": asdict(self.cart.lines[product.sku_id]), "note": norm.get("note", ""),
                "cart_total_inr": self.cart.total, "lines_in_cart": len(self.cart.lines)}

    def remove_line(self, sku_id: str) -> dict:
        sku = str(sku_id).strip().upper()
        if sku not in self.cart.lines:
            return {"ok": False, "error": "not_in_cart", "message": f"{sku} is not in the order."}
        del self.cart.lines[sku]
        self.cart.version += 1
        return {"ok": True, "cart_total_inr": self.cart.total, "lines_in_cart": len(self.cart.lines)}

    # ----------------------------------------------------------------- read-back & confirm
    def basket_gap(self) -> dict | None:
        """The order is well below this shop's usual value and some usual, in-stock items are not in it."""
        tov = self.retailer["typical_order_value_inr"]
        if not self.cart.lines or getattr(self, "basket_checked", False) or \
                self.cart.total >= tov * config.BASKET_CHECK_SHARE:
            return None
        usual = [row for row in self.store.retailer_history(self.retailer["retailer_id"])
                 if row["sku_id"] not in self.cart.lines and self.store.available(self.distributor_id, row["sku_id"]) > 0]
        usual.sort(key=lambda r: r["avg_monthly_qty"] * self.store.product(r["sku_id"]).price, reverse=True)
        if not usual:
            return None
        return {"order_inr": self.cart.total, "usual_order_inr": tov,
                "usual_items_not_ordered": [self.store.product(r["sku_id"]).label for r in usual[:2]]}

    def summary(self, mark_readback: bool = True) -> dict:
        lines = [asdict(line) for line in self.cart.lines.values()]
        gap = self.basket_gap() if mark_readback else None
        if gap:                          # ask first; the read-back comes after their answer
            self.basket_checked = True
            mark_readback = False
        if mark_readback and lines:
            self.cart.readback_version = self.cart.version
            self.readback_turn = self.retailer_turns
        tov = self.retailer["typical_order_value_inr"]
        total = self.cart.total
        result = {
            "ok": True, "lines": [{k: x[k] for k in ("sku_id", "product", "pack_size", "qty_units",
                                                     "unit_price_inr", "line_value_inr")} for x in lines],
            "total_inr": total, "readback_version": self.cart.readback_version,
            "instruction": "Read back EVERY line (product, pack, quantity) and the total, then ask for a clear yes.",
        }
        if gap:
            result["basket_check"] = gap
            result["instruction"] = (
                f"Do not read back yet. This order (Rs {gap['order_inr']}) is well below this shop's usual "
                f"Rs {gap['usual_order_inr']}. Ask ONE light question: is anything else running low, for example "
                f"{' or '.join(gap['usual_items_not_ordered'])}? Add what they ask for; then call get_order_summary "
                "again and read back. If they say no, read back straight away. Never push.")
            return result
        if not lines:
            result["instruction"] = "The order is empty. Nothing to read back."
        elif total > tov * config.HARD_CAP_MULTIPLIER:
            result["value_flag"] = "HOLD_FOR_HUMAN_VERIFICATION"
            result["instruction"] += (" The total is unusually high versus this shop's typical order; tell the "
                                      "retailer a sales colleague will verify before dispatch.")
        elif total > tov * config.SOFT_CAP_MULTIPLIER:
            result["value_flag"] = "RECONFIRM_VALUE"
            result["instruction"] += " Mention the total clearly - it is much higher than this shop's usual order."
        return result

    def confirm(self, retailer_utterance: str) -> dict:
        if self.confirmed_order:
            return {"ok": True, "already_confirmed": True, "order_id": self.confirmed_order["order_id"]}
        if not self.cart.lines:
            return {"ok": False, "error": "empty_order", "message": "Nothing to confirm."}
        if self.cart.readback_version != self.cart.version:
            return {"ok": False, "error": "readback_required",
                    "message": "The order changed (or was never read back). Call get_order_summary, read back "
                               "the full order and ask for confirmation again."}
        if self.readback_turn is not None and self.retailer_turns <= self.readback_turn:
            return {"ok": False, "error": "await_retailer_answer",
                    "message": "Read the order back to the retailer and wait for their answer before confirming."}
        if not retailer_utterance or is_negative(retailer_utterance):
            return {"ok": False, "error": "no_explicit_yes",
                    "message": "Retailer did not clearly confirm. Ask again or make the requested change."}
        if requests_change(retailer_utterance):
            return {"ok": False, "error": "change_requested",
                    "message": ("The retailer said yes but also asked for a change. Make the change first, read the "
                                "full order back again, then ask for confirmation.")}

        quantities = {sku: line.qty_units for sku, line in self.cart.lines.items()}
        ok, short = self.store.reserve(self.distributor_id, quantities, owner=self.call_id)
        if not ok:
            return {"ok": False, "error": "stock_changed", "available_now": short,
                    "message": "Stock changed during the call. Tell the retailer the available quantities and "
                               "update the order."}

        now = datetime.now().astimezone()
        rid = self.retailer["retailer_id"]
        from app import state
        shared = state.shared()
        # with shared state, a replayed confirmation (retry after a crash) gets the same order number
        order_id = (shared.order_id_for_call(self.call_id, f"ORD-{config.SIM_DATE:%Y%m%d}-{rid}-") if shared
                    else next_order_id(rid))
        hold = self.cart.total > self.retailer["typical_order_value_inr"] * config.HARD_CAP_MULTIPLIER
        self.confirmed_order = {
            "order_id": order_id,
            "idempotency_key": f"{self.call_id}-{order_id}",
            "call_id": self.call_id,
            "created_at": now.isoformat(timespec="seconds"),
            "channel": "AI_TELECALL",
            "retailer_id": rid, "retailer_name": self.retailer["name"],
            "dialled_contact_id": self.retailer["contact_id"],
            "distributor_id": self.distributor_id,
            "lines": [{**asdict(line), "stock_at_confirm": self.store.available(self.distributor_id, sku) + line.qty_units}
                      for sku, line in self.cart.lines.items()],
            "total_value_inr": self.cart.total,
            "pricing_basis": "Distributor_Billing_Price_INR",
            "confirmation": {
                "status": "PENDING_HUMAN_VERIFICATION" if hold else "CONFIRMED",
                "method": "verbal_after_full_readback",
                "readback_version": self.cart.readback_version,
                "retailer_utterance": retailer_utterance,
                "confirmed_at": now.isoformat(timespec="seconds"),
            },
        }
        return {"ok": True, "order": self.confirmed_order, "hold_for_review": hold}
