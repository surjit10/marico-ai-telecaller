"""Sales dashboard, field intelligence and the cross-sell learning loop (no API key: stand-in model)."""
import csv
import json

import pytest
from fastapi.testclient import TestClient

from app import analytics, config, learning, server
from app.data_store import get_store
from app.recommender import build_call_brief
from scripts import stub_model


@pytest.fixture
def stub(monkeypatch):
    from app import agent as agent_mod
    monkeypatch.setattr(agent_mod, "make_llm", lambda *a, **k: stub_model.StubSalesLLM())
    monkeypatch.setattr(agent_mod, "make_fallback_chain", lambda: [])


def _offers(rows):
    path = config.TASKS_DIR / "offers.csv"
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["task_id", "created_at", "call_id", "retailer_id", "retailer_name",
                                          "offer_type", "sku_id", "response", "reason"])
        w.writeheader()
        for i, (rid, sku, resp) in enumerate(rows):
            w.writerow({"task_id": f"OFF-{i}", "call_id": f"CALL-{i}", "retailer_id": rid, "offer_type": "cross_sell",
                        "sku_id": sku, "response": resp})


# ---------------------------------------------------------------------------- learning loop
def test_no_answered_offers_means_no_change():
    assert learning.cross_sell_adjustment("P020", "High") == (0.0, "")
    _offers([("R069", "P020", "offered")] * 5)               # offered but not answered: no evidence
    assert learning.cross_sell_adjustment("P020", "High") == (0.0, "")


def test_refused_product_sinks_and_accepted_rises():
    store = get_store()
    before = build_call_brief(store, "R069")["cross_sell"]["sku_id"]
    _offers([("R069", before, "declined")] * 30)
    bonus, why = learning.cross_sell_adjustment(before, store.retailers["R069"]["segment"])
    assert bonus < -2 and "0 of 30" in why
    after = build_call_brief(store, "R069")["cross_sell"]["sku_id"]
    assert after != before                                    # shops keep refusing it: something else is offered

    _offers([("R069", before, "accepted")] * 30)
    bonus, why = learning.cross_sell_adjustment(before, store.retailers["R069"]["segment"])
    assert bonus > 3 and "30 of 30" in why
    assert build_call_brief(store, "R069")["cross_sell"]["sku_id"] == before


def test_segment_evidence_is_used_when_there_is_enough():
    _offers([("R069", "P020", "accepted")] * 6 + [("R001", "P020", "declined")] * 6)
    seg = get_store().retailers["R069"]["segment"]
    assert "shops accepted" in learning.cross_sell_adjustment("P020", seg)[1]


# ---------------------------------------------------------------------------- dashboard
def _one_order_call(text_qty="6 bhej do"):
    from app.agent import Agent
    agent = Agent("R069", hindi_script="roman")
    agent.start()
    for text in ["हाँ जी", text_qty, "nahi, wo nahi chahiye", "haan kar do"]:
        agent.respond(text)
        if agent.session.ended:
            break
    return agent


def test_kpis_and_dispatch_from_a_real_call(stub):
    agent = _one_order_call()
    assert agent.session.order.confirmed_order
    rep = analytics.report("live")
    k = rep["kpis"]
    assert k["conversion"]["orders"] == 1 and k["conversion"]["order_conversion"] == 1.0
    assert k["order_value"]["average_inr"] == agent.session.order.confirmed_order["total_value_inr"]
    assert k["assortment"]["cross_sell_offers_answered"] == 1 and k["assortment"]["cross_sell_accepted"] == 0
    assert rep["dispatch"][0]["distributor_id"] == "D007" and rep["dispatch"][0]["orders"] == 1
    assert rep["intelligence"]["cross_sell_answers"][0]["declined"] == 1


def test_lost_demand_is_read_from_out_of_stock_answers():
    log = config.CALL_LOGS_DIR / "CALL-test.jsonl"
    events = [{"event": "call_start", "retailer_id": "R017"},
              {"event": "retailer", "text": "Saffola Oats 5 bhej do"},
              {"event": "tool", "tool": "add_or_update_line", "args": {"sku_id": "P009", "quantity": 5},
               "result": {"ok": False, "error": "out_of_stock", "alternatives": []}},
              {"event": "call_end", "outcome": "declined"}]
    log.write_text("\n".join(json.dumps(e) for e in events), encoding="utf-8")
    lost = analytics.report("live")["intelligence"]["lost_demand_on_calls"]
    assert lost[0]["sku_id"] == "P009" and lost[0]["distributor_id"] == "D002"
    assert lost[0]["units_short"] == 5 and lost[0]["value_short_inr"] == 5 * get_store().product("P009").price


def test_restock_alerts_come_from_the_data():
    gaps = analytics.stock_gaps()
    assert gaps and all(g["shops"] >= 1 and g["monthly_value_inr"] >= 0 for g in gaps)
    store = get_store()
    assert all(store.available(g["distributor_id"], g["sku_id"]) == 0 for g in gaps)


def test_dashboard_routes(stub):
    _one_order_call()
    client = TestClient(server.app)
    assert client.get("/dashboard").status_code == 200
    assert any(r["id"] == "live" for r in client.get("/api/runs").json())
    d = client.get("/api/dashboard", params={"run": "live"}).json()
    assert d["kpis"]["conversion"]["orders"] == 1
    assert client.get("/api/dashboard", params={"run": "../../etc"}).status_code == 404


def test_upsell_answers_are_not_counted_as_cross_sell():
    path = config.TASKS_DIR / "offers.csv"
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["task_id", "call_id", "retailer_id", "offer_type", "sku_id", "response"])
        w.writeheader()
        w.writerow({"task_id": "O1", "call_id": "C1", "retailer_id": "R001", "offer_type": "cross_sell",
                    "sku_id": "P016", "response": "accepted"})
        w.writerow({"task_id": "O2", "call_id": "C2", "retailer_id": "R001", "offer_type": "upsell",
                    "sku_id": "P007", "response": "accepted"})
    rep = analytics.report("live")
    a = rep["kpis"]["assortment"]
    assert a["cross_sell_offers_answered"] == 1 and a["upsell_offers_answered"] == 1 and a["upsell_accepted"] == 1
    kinds = {r["sku_id"]: r["offer_type"] for r in rep["intelligence"]["cross_sell_answers"]}
    assert kinds == {"P016": "cross_sell", "P007": "upsell"}
