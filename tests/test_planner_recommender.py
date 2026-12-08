from datetime import datetime

from app.planner import build_call_plan
from app.recommender import build_call_brief
from app.timeparse import parse_callback_time


def test_dnc_retailers_never_called(store):
    plan = {p["retailer_id"]: p for p in build_call_plan(store)}
    for rid in ("R001", "R025", "R082"):
        assert not plan[rid]["call_today"] and plan[rid]["status"] == "EXCLUDED:DNC"


def test_plan_is_ordered_by_window_then_priority(store):
    calls = [p for p in build_call_plan(store) if p["call_today"]]
    assert calls, "expected some calls today"
    order = ["10:00-12:00", "12:00-14:00", "15:00-17:00", "17:00-19:00"]
    idx = [order.index(p["calling_window"]) for p in calls]
    assert idx == sorted(idx)


def test_brief_is_inventory_aware(store):
    b = build_call_brief(store, "R064")
    assert all(x["distributor_stock"] > 0 for x in b["replenish"])
    assert all(x["suggested_qty"] <= x["distributor_stock"] for x in b["replenish"])
    assert "P002" in {x["sku_id"] for x in b["unavailable_history_skus"]}         # 0 at D007
    p001 = next(x for x in b["replenish"] if x["sku_id"] == "P001")
    assert p001["suggested_qty"] == 10                                             # worked example in docs/business_logic.md


def test_cross_sell_is_new_to_store_and_in_stock(store):
    for rid in ("R064", "R011", "R023"):
        b = build_call_brief(store, rid)
        bought = {r["sku_id"] for r in store.retailer_history(rid)}
        names = {store.product(s).name for s in bought}
        cs = b["cross_sell"]
        if cs:
            assert cs["sku_id"] not in bought
            assert store.product(cs["sku_id"]).name not in names
            assert cs["trial_qty"] <= store.available(store.retailer(rid)["distributor_id"], cs["sku_id"])


def test_label_validation(store):
    assert build_call_brief(store, "R011")["cross_sell_label_check"]["validated_as"] == "trade_up"
    assert build_call_brief(store, "R023")["cross_sell_label_check"]["validated_as"].startswith("replenish")


def test_callback_time_parsing():
    now = datetime(2026, 11, 20, 10, 10).astimezone()
    assert parse_callback_time("after 5 PM", now)["callback_at"].startswith("2026-11-20T17:00")
    assert parse_callback_time("kal shaam 5 baje", now)["callback_at"].startswith("2026-11-21T17:00")
    assert parse_callback_time("kal subah", now)["callback_at"].startswith("2026-11-21T10:00")
    assert parse_callback_time("2 ghante baad", now)["callback_at"].startswith("2026-11-20T12:10")
    assert parse_callback_time("raat 9 baje", now)["callback_at"].startswith("2026-11-21")   # outside hours
