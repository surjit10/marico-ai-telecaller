"""Learning from earlier calls: upsell learning, the basket check, open-complaint follow-up and win-back calls.

No API key needed: these test the recommender, the order session and the tools directly.
"""
from datetime import datetime

from app import config, records
from app.order_state import OrderSession
from app.planner import score_retailer
from app.recommender import build_call_brief, pick_upsell
from app.tools import CallSession, execute_tool


def _offers(rows):
    for i, (kind, sku, response, rid) in enumerate(rows):
        records.write_task("offer", {"task_id": f"OFF-{i}", "created_at": datetime.now().astimezone().isoformat(),
                                     "call_id": f"CALL-{i}", "retailer_id": rid, "retailer_name": "x",
                                     "offer_type": kind, "sku_id": sku, "response": response, "reason": "test"})


def _complaint(rid, details="Parachute bottles leaked"):
    records.write_task("complaint", {"task_id": "COM-abc123", "created_at": datetime.now().astimezone().isoformat(),
                                     "call_id": "CALL-1", "retailer_id": rid, "retailer_name": "x",
                                     "category": "damaged", "details": details, "reference": "",
                                     "escalation_id": "ESC-1"})


# ------------------------------------------------------------------ 1. upsell learning
def test_upsell_without_answers_is_unchanged(store):
    up = pick_upsell(store, store.retailer("R009"), store.retailer_history("R009"))
    assert up and up["to_sku"] == "P007" and "learned" not in up["reason"]


def test_upsell_that_shops_keep_refusing_is_dropped(store):
    _offers([("upsell", "P007", "declined", "R001")] * 20)
    assert pick_upsell(store, store.retailer("R009"), store.retailer_history("R009")) is None


def test_upsell_that_shops_accept_says_so(store):
    _offers([("upsell", "P007", "accepted", "R001")] * 6)
    up = pick_upsell(store, store.retailer("R009"), store.retailer_history("R009"))
    assert up and "learned: 6 of 6" in up["reason"]


def test_cross_sell_answers_do_not_move_upsell(store):
    _offers([("cross_sell", "P007", "declined", "R001")] * 20)
    up = pick_upsell(store, store.retailer("R009"), store.retailer_history("R009"))
    assert up and "learned" not in up["reason"]


def test_offered_item_added_to_order_is_logged_as_accepted(store):
    s = CallSession(store, "R064")
    s.identity = "confirmed"
    xs = s.brief["cross_sell"]["sku_id"]
    s.offered_skus.add(xs)
    s.offers["cross_sell"] = 1
    s.recent_utterances = ["haan, 4 bhej do"]
    s.last_agent_text = f"{store.product(xs).label} 4 piece try karenge?"
    res = execute_tool(s, "add_or_update_line", {"sku_id": xs, "quantity": 4, "source": "cross_sell"})
    assert res["ok"]
    rows = (config.TASKS_DIR / "offers.csv").read_text(encoding="utf-8")
    assert f"cross_sell,{xs},accepted" in rows
    # a later record_offer for the same answer is not counted twice
    assert execute_tool(s, "record_offer", {"offer_type": "cross_sell", "sku_id": xs,
                                            "response": "accepted"})["message"] == "Already recorded."
    rows = (config.TASKS_DIR / "offers.csv").read_text(encoding="utf-8")
    assert rows.count(f"cross_sell,{xs},accepted") == 1


# ------------------------------------------------------------------ 2. basket check
def test_small_order_asks_once_before_the_readback(store, monkeypatch):
    monkeypatch.setattr(config, "BASKET_CHECK_SHARE", 0.6)
    order = OrderSession(store, "R064", "T")
    order.add_or_update_line("P001", 5)                       # Rs 880 against a usual Rs 6,267
    first = order.summary()
    assert first["basket_check"]["usual_order_inr"] == 6267
    assert len(first["basket_check"]["usual_items_not_ordered"]) == 2
    assert "Do not read back yet" in first["instruction"]
    assert order.cart.readback_version != order.cart.version  # not read back yet: confirm stays blocked
    second = order.summary()
    assert "basket_check" not in second and order.cart.readback_version == order.cart.version


def test_normal_sized_order_goes_straight_to_readback(store, monkeypatch):
    monkeypatch.setattr(config, "BASKET_CHECK_SHARE", 0.6)
    order = OrderSession(store, "R064", "T")
    order.add_or_update_line("P001", 26)
    order.add_or_update_line("P006", 10)
    res = order.summary()
    assert "basket_check" not in res and res["instruction"].startswith("Read back")


# ------------------------------------------------------------------ 3. open complaint and win-back
def test_open_complaint_is_followed_up_before_selling(store):
    _complaint("R064")
    brief = build_call_brief(store, "R064")
    focus = brief["call_focus"]
    assert focus["type"] == "open_complaint" and focus["complaint_id"] == "COM-abc123"
    assert "leaked" in focus["say_first"]
    assert brief["cross_sell"] is None and brief["upsell"] is None       # no offers to an unhappy shop
    assert "OPEN_COMPLAINT:COM-abc123" in score_retailer(store, "R064", 0.5)["reasons"]


def test_old_complaint_is_not_reopened(store, monkeypatch):
    _complaint("R064")
    monkeypatch.setattr(config, "OPEN_COMPLAINT_DAYS", 0)
    assert build_call_brief(store, "R064")["call_focus"] is None


def test_lapsed_shop_gets_a_win_back_opening(store):
    brief = build_call_brief(store, "R080")                   # 16 days without an order, usually every 5
    assert brief["call_focus"]["type"] == "win_back"
    assert brief["call_focus"]["days_since_last_order"] == 16
    assert "WIN_BACK(16d/5d)" in score_retailer(store, "R080", 0.5)["reasons"]


def test_regular_shop_has_no_special_opening(store):
    assert build_call_brief(store, "R064")["call_focus"] is None
