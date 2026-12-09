"""Order integrity: consent before adding, "yes, but" confirmations, identity, order IDs, quantities.

Each test reproduces a finding from the requirements audit (probes P1-P8). Scripted model, no API key.
"""
import dataclasses
import math
from fractions import Fraction

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from app import config
from app.agent import Agent
from app.llm import LLMError, ScriptedLLM
from app.order_state import OrderSession, requests_change


def make_agent(store, rid, steps):
    return Agent(rid, llm=ScriptedLLM(steps), store=store, fallback_llm=None)


def results(turn, name):
    return [t["result"] for t in turn.tool_trace if t["tool"] == name]


def ready(store, rid="R064", sku="P001", qty=5):
    order = OrderSession(store, rid, "T")
    order.add_or_update_line(sku, qty)
    order.summary()
    order.retailer_turns += 1
    return order


# ------------------------------------------------------------------ consent before adding (audit P5, live S1)
def test_item_the_retailer_never_asked_for_is_refused(store):
    agent = make_agent(store, "R064", [
        ("", [("verify_identity", {"status": "confirmed"}),
              ("add_or_update_line", {"sku_id": "P006", "quantity": 10}),
              ("add_or_update_line", {"sku_id": "P018", "quantity": 8, "source": "replenishment"})]),
        ("Saffola Gold 10 note kiya. Nihar Naturals 500 ml bhi 8 bhej doon?", []),
    ])
    agent.start()
    turn = agent.respond("Haan ji, Saffola Gold 1 litre 10 bhej do")
    assert results(turn, "add_or_update_line")[1]["error"] == "needs_retailer_consent"
    assert set(agent.session.order.cart.lines) == {"P006"}


def test_offered_item_can_be_added_after_a_yes(store):
    agent = make_agent(store, "R064", [
        ("", [("verify_identity", {"status": "confirmed"})]),
        ("Last time you took 9 Parachute 500 ml. Shall I send 10?", []),
        ("", [("add_or_update_line", {"sku_id": "P001", "quantity": 10})]), ("Done.", []),
    ])
    agent.start()
    agent.respond("haan ji")
    agent.respond("haan bhej do")
    assert agent.session.order.cart.lines["P001"].qty_units == 10


def test_offered_item_is_not_added_after_a_no(store):
    agent = make_agent(store, "R064", [
        ("", [("verify_identity", {"status": "confirmed"})]),
        ("Parachute 500 ml 10 bhej doon?", []),
        ("", [("add_or_update_line", {"sku_id": "P001", "quantity": 10})]), ("Theek hai.", []),
    ])
    agent.start()
    agent.respond("haan ji")
    turn = agent.respond("nahi, abhi nahi")
    assert results(turn, "add_or_update_line")[0]["error"] == "needs_retailer_consent"


def test_native_script_brand_counts_as_asking(store):
    agent = make_agent(store, "R064", [
        ("", [("verify_identity", {"status": "confirmed"}), ("add_or_update_line", {"sku_id": "P001", "quantity": 12})]),
        ("ठीक है।", []),
    ])
    agent.start()
    agent.respond("हाँ जी, पैराशूट 500 ml के 12 भेज दो")
    assert agent.session.order.cart.lines["P001"].qty_units == 12


# ------------------------------------------------------------------ "yes, but" is not a confirmation (audit P1)
@pytest.mark.parametrize("utterance,change", [
    ("haan theek hai, lekin Saffola hata do", True), ("yes but make it 12", True), ("haan, 12 kar do", True),
    ("हाँ, लेकिन पैराशूट हटा दो", True), ("Haan confirm", False), ("Yes, confirm.", False),
    ("हाँ, कन्फर्म कर दो", False), ("ஆமாம், உறுதி செய்யுங்க", False), ("હા, કન્ફર્મ કરો", False),
])
def test_change_requests_are_detected(utterance, change):
    assert requests_change(utterance) is change


def test_yes_but_does_not_confirm(store):
    res = ready(store).confirm("haan theek hai, lekin Saffola hata do")
    assert res["error"] == "change_requested"


# ------------------------------------------------------------------ identity (audit P6, P7)
def test_hello_does_not_confirm_identity(store):
    agent = make_agent(store, "R064", [("", [("verify_identity", {"status": "confirmed"})]), ("Kya yeh Mahalaxmi Agency hai?", [])])
    agent.start()
    turn = agent.respond("hello?")
    assert results(turn, "verify_identity")[0]["error"] == "identity_unclear"
    assert agent.session.identity == "unverified" and "CALL BRIEF" not in agent.system_prompt()


@pytest.mark.parametrize("said,ok", [
    ("Haan ji, main hi bol raha hoon", True), ("हो, मीच बोलतोय", True), ("ஆமாம், சொல்லுங்க", True),
    ("Nahi ji, galat number", False), ("Parachute 500 ml khatam hai", False), ("hello?", False),
])
def test_identity_phrases(said, ok):
    from app.language import confirms_identity
    assert confirms_identity(said, "Mahalaxmi Agency") is ok


def test_same_name_shops_are_told_apart_by_the_number_dialled(store, monkeypatch):
    from app import agent as agent_mod, server
    a, b = store.retailer("R053"), store.retailer("R073")
    assert a["name"] == b["name"] and a["city"] == b["city"] and a["contact_id"] != b["contact_id"]
    assert store.retailer_by_contact(b["contact_id"])["retailer_id"] == "R073"
    monkeypatch.setattr(agent_mod, "make_llm", lambda *x, **k: ScriptedLLM([]))
    monkeypatch.setattr(agent_mod, "make_fallback_chain", lambda: [])
    monkeypatch.setattr(agent_mod, "get_store", lambda: store)
    monkeypatch.setattr(server, "get_store", lambda: store)
    started = TestClient(server.app).post("/api/call/start", json={"contact_id": b["contact_id"]}).json()
    assert started["retailer"]["retailer_id"] == "R073" and started["retailer"]["distributor_id"] == b["distributor_id"]


# ------------------------------------------------------------------ order IDs, stock, MOQ, removal (audit P2, P3, P8)
def test_concurrent_confirmations_get_unique_order_ids(store):
    first, second = ready(store), ready(store)
    a = first.confirm("haan")["order"]
    b = second.confirm("haan")["order"]
    assert a["order_id"] != b["order_id"] and a["dialled_contact_id"] == store.retailer("R064")["contact_id"]


def test_stock_sold_by_another_call_is_rechecked_at_confirmation(store):
    a, b = ready(store, qty=20), ready(store, "R061", "P001", 20)          # D007 has 26 x P001
    assert a.confirm("haan")["ok"]
    res = b.confirm("haan")
    assert res["error"] == "stock_changed" and res["available_now"]["P001"] == 6


def test_moq_is_enforced(store):
    store.products["P001"] = dataclasses.replace(store.products["P001"], moq=6)   # the data has MOQ 1 everywhere
    order = OrderSession(store, "R064", "T")
    assert order.add_or_update_line("P001", 4)["error"] == "below_moq"
    assert order.add_or_update_line("P001", 6)["ok"]


def test_remove_line_marks_the_read_back_stale(store):
    order = ready(store)
    order.add_or_update_line("P006", 3)
    order.summary()
    assert order.remove_line("P006")["ok"] and order.remove_line("P006")["error"] == "not_in_cart"
    order.retailer_turns += 1
    assert order.confirm("haan")["error"] == "readback_required"


# ------------------------------------------------------------------ replenishment and planner (audit Section 4)
def test_suggested_quantity_matches_exact_arithmetic_on_all_rows(store):
    from app.recommender import suggested_quantity
    xl = pd.read_excel(config.DATA_PATH, sheet_name=None)
    mismatches = []
    for r in xl["Purchase_History"].itertuples():
        shop = store.retailer(r.Retailer_ID)
        daily = Fraction(int(r.Average_Monthly_Quantity_Units), 30)
        on_hand = max(Fraction(0), r.Last_Order_Quantity_Units - daily * r.Days_Since_Last_Order)
        q = daily * (shop["purchase_frequency_days"] + (5 if shop["segment"] == "Rural / Semi-urban" else 3)) - on_hand
        if r.Last_Order_Quantity_Units > r.Previous_Order_Quantity_Units and r.Last_Order_Quantity_Units > r.Average_Monthly_Quantity_Units:
            q *= Fraction(11, 10)
        row = {"last_qty": r.Last_Order_Quantity_Units, "prev_qty": r.Previous_Order_Quantity_Units,
               "avg_monthly_qty": r.Average_Monthly_Quantity_Units, "days_since": r.Days_Since_Last_Order}
        if suggested_quantity(row, shop) != max(1, math.ceil(q)):
            mismatches.append((r.Retailer_ID, r.SKU_ID))
    assert mismatches == []


def test_planner_skips_a_shop_without_history(store):
    from app.planner import build_call_plan
    store.history["R064"] = []
    row = next(r for r in build_call_plan(store) if r["retailer_id"] == "R064")
    assert row["status"] == "EXCLUDED:NO_HISTORY" and not row["call_today"]


# ------------------------------------------------------------------ per-turn time budget
def test_turn_time_budget_stops_further_model_calls(store, monkeypatch):
    monkeypatch.setattr(config, "TURN_TIME_BUDGET_S", 0.0)
    calls = []

    class Slow:
        provider, model = "fake", "slow"

        def chat(self, *a, **k):
            calls.append(1)
            raise LLMError("rate_limit", "busy")

    agent = Agent("R064", llm=Slow(), store=store, fallback_llm=[Slow(), Slow()])
    agent.start()
    turn = agent.respond("haan ji")
    assert turn.error and "time budget" in turn.error and len(calls) == 0


# ------------------------------------------------------------------ misheard quantity (manual test, 9 Dec)
def _offer_then(store, said, qty):
    agent = make_agent(store, "R064", [
        ("", [("verify_identity", {"status": "confirmed"})]),
        ("Parachute 500 ml 10 bhej doon?", []),
        ("", [("add_or_update_line", {"sku_id": "P001", "quantity": qty})]), ("Ji.", []),
    ])
    agent.start()
    agent.respond("haan ji")
    return agent, agent.respond(said)


def test_clock_time_is_not_a_yes_to_the_suggested_quantity(store):
    agent, turn = _offer_then(store, "मुझे 11:30 चाहिए", 10)
    res = results(turn, "add_or_update_line")[0]
    assert res["error"] == "needs_clarification" and "clock time" in res["message"]
    assert "P001" not in agent.session.order.cart.lines


def test_quantity_the_retailer_said_is_added(store):
    agent, _ = _offer_then(store, "12 पीस भेज दो", 12)
    assert agent.session.order.cart.lines["P001"].qty_units == 12


def test_dozen_is_not_mistaken_for_a_different_number(store):
    agent, _ = _offer_then(store, "2 darjan bhej do", 24)
    assert agent.session.order.cart.lines["P001"].qty_units == 24


def test_goodbye_after_an_order_is_a_fixed_line(store):
    agent = make_agent(store, "R064", [
        ("", [("verify_identity", {"status": "confirmed"})]),
        ("Parachute 500 ml kitne bhejun?", []),
        ("", [("add_or_update_line", {"sku_id": "P001", "quantity": 12})]),
        ("", [("get_order_summary", {})]),
        ("Parachute 500 ml 12 pieces, total 2,112 rupaye. Place kar doon?", []),
        ("", [("confirm_order", {"retailer_utterance": "haan kar do"})]),
        ("Dhanyavaad, Mahal Mahala x hai. Order 0001.", [("end_call", {"outcome": "order_placed"})]),
    ])
    agent.start()
    agent.respond("Haan boliye")
    agent.respond("Parachute 12 piece bhej do")
    turn = agent.respond("Haan kar do")
    order = agent.session.order.confirmed_order
    assert order and order["order_id"][-4:] in turn.text and turn.ended
    assert "Mahala x" not in turn.text and "WhatsApp" in turn.text
