from app.order_state import OrderSession


def session(store, rid="R064"):
    return OrderSession(store, rid, "CALL-test")


def read_back(s):
    """Agent reads the order back, then the retailer answers (a new turn)."""
    out = s.summary()
    s.retailer_turns += 1
    return out


def test_price_is_computed_from_billing_price(store):
    s = session(store)
    res = s.add_or_update_line("P001", 12)
    assert res["ok"] and res["line"]["line_value_inr"] == 12 * 176


def test_quantity_change_replaces_not_adds(store):                # CS04 / S4
    s = session(store)
    s.add_or_update_line("P006", 10)
    s.add_or_update_line("P006", 15)
    assert s.cart.lines["P006"].qty_units == 15


def test_out_of_stock_is_rejected_with_alternatives(store):       # CS03 / S2 (P002 = 0 at D007)
    res = session(store).add_or_update_line("P002", 10)
    assert res["error"] == "out_of_stock"
    assert {a["sku_id"] for a in res["alternatives"]} <= {"P017", "P001"}


def test_cannot_exceed_distributor_stock(store):                   # CS13 (R023 / D003 has 11 x P001)
    res = session(store, "R023").add_or_update_line("P001", 15)
    assert res["error"] == "exceeds_stock" and res["available"] == 11


def test_unknown_sku_rejected(store):
    assert session(store).add_or_update_line("P999", 1)["error"] == "unknown_sku"


def test_confirm_requires_current_readback(store):                 # CS17 / S4
    s = session(store)
    s.add_or_update_line("P001", 12)
    assert s.confirm("haan")["error"] == "readback_required"       # never read back
    read_back(s)
    s.add_or_update_line("P001", 10)                               # change after read-back -> stale
    assert s.confirm("haan")["error"] == "readback_required"
    read_back(s)
    res = s.confirm("haan kar do")
    assert res["ok"] and res["order"]["confirmation"]["status"] == "CONFIRMED"
    assert [l["qty_units"] for l in res["order"]["lines"]] == [10]


def test_negative_answer_does_not_confirm(store):
    s = session(store)
    s.add_or_update_line("P001", 5)
    read_back(s)
    assert s.confirm("nahi abhi ruko")["error"] == "no_explicit_yes"


def test_confirm_reserves_stock(store):
    s = session(store)
    s.add_or_update_line("P001", 20)                               # D007 has 26
    read_back(s)
    assert s.confirm("yes")["ok"]
    assert store.available("D007", "P001") == 6
    other = OrderSession(store, "R061", "CALL-2")                  # R061 is also on D007
    assert other.add_or_update_line("P001", 10)["error"] == "exceeds_stock"


def test_order_record_has_required_fields(store):                  # required fields: retailer, distributor, SKU, qty, value, status
    s = session(store)
    s.add_or_update_line("P001", 2)
    read_back(s)
    order = s.confirm("ok")["order"]
    for key in ("retailer_id", "distributor_id", "lines", "total_value_inr", "confirmation"):
        assert key in order
    assert order["lines"][0]["sku_id"] == "P001" and order["confirmation"]["status"] == "CONFIRMED"


def test_value_flags(store):
    s = session(store, "R023")                                     # typical order Rs 3,227
    s.add_or_update_line("P003", 30)                               # 30 x 328 = 9,840 (> 2.5x)
    assert read_back(s)["value_flag"] == "RECONFIRM_VALUE"
    s.add_or_update_line("P003", 45)                               # 14,760 (> 4x) -> human verification
    assert read_back(s)["value_flag"] == "HOLD_FOR_HUMAN_VERIFICATION"
    order = s.confirm("haan")["order"]
    assert order["confirmation"]["status"] == "PENDING_HUMAN_VERIFICATION"


def test_cannot_confirm_in_same_breath_as_readback(store):
    s = session(store)
    s.add_or_update_line("P001", 5)
    s.summary()                                                    # read back, but retailer has not answered yet
    assert s.confirm("haan")["error"] == "await_retailer_answer"
    s.retailer_turns += 1                                          # retailer says "haan"
    assert s.confirm("haan")["ok"]
