"""HTTP layer of the Call Console and the mock OMS endpoint (scripted LLM: no API key, no tokens)."""
import pytest
from fastapi.testclient import TestClient

from app import agent as agent_mod
from app import config, server
from app.llm import ScriptedLLM

SCRIPT = [
    ("", [("verify_identity", {"status": "confirmed"})]),
    ("Ji, Parachute 500 ml kitne bhejoon?", []),
    ("", [("add_or_update_line", {"sku_id": "P001", "quantity": 12})]),
    ("", [("get_order_summary", {})]),
    ("Parachute 500 ml 12 pieces, total 2,112. Confirm karoon?", []),
    ("", [("confirm_order", {"retailer_utterance": "haan kar do"})]),
    ("Order ho gaya ji. Dhanyavaad!", [("end_call", {"outcome": "order_placed"})]),
]


@pytest.fixture
def client(store, monkeypatch):
    monkeypatch.setattr(agent_mod, "make_llm", lambda *a, **k: ScriptedLLM(list(SCRIPT)))
    monkeypatch.setattr(agent_mod, "make_fallback_chain", lambda: [])
    monkeypatch.setattr(agent_mod, "get_store", lambda: store)
    monkeypatch.setattr(server, "get_store", lambda: store)
    server._calls.clear()
    return TestClient(server.app)


def test_console_page_and_assets_are_served(client):
    assert "Call Console" in client.get("/").text
    for asset in ("app.js", "style.css"):
        assert client.get(f"/static/{asset}").status_code == 200


def test_health_config_and_retailers(client):
    assert client.get("/api/health").json()["ok"]
    cfg = client.get("/api/config").json()
    assert cfg["locales"]["Tamil"] == "ta-IN" and len(cfg["languages"]) == 11
    assert cfg["fillers"]["Tamil"] and cfg["fillers"]["Hindi"]["devanagari"]
    rows = client.get("/api/retailers").json()
    assert len(rows) == 100
    assert next(r for r in rows if r["retailer_id"] == "R001")["dnc"]


def test_full_call_over_http(client):
    start = client.post("/api/call/start", json={"retailer_id": "R064", "hindi_script": "devanagari"}).json()
    assert "Marico" in start["text"] and start["locale"] == "hi-IN" and start["brief"]["replenish"]
    cid = start["call_id"]
    client.post("/api/turn", json={"call_id": cid, "text": "हाँ जी"})
    t2 = client.post("/api/turn", json={"call_id": cid, "text": "ek darjan bhej do", "confidence": 0.93, "stt_ms": 640}).json()
    assert t2["state"]["cart"][0]["qty"] == 12 and t2["state"]["readback_current"]
    t3 = client.post("/api/turn", json={"call_id": cid, "text": "haan kar do"}).json()
    assert t3["ended"] and t3["order"]["total_value_inr"] == 2112
    order = client.get(f"/api/orders/{t3['order']['order_id']}").json()
    assert order["confirmation"]["status"] == "CONFIRMED" and order["oms_sync"]["status"] == "ACCEPTED"
    assert order["notification"]["channel"] == "whatsapp" and t3["order"]["notification"]["text"]
    assert client.get(f"/api/call/{cid}/state").json()["state"]["outcome"] == "order_placed"


def test_dnc_retailer_is_not_dialled(client):
    d = client.post("/api/call/start", json={"retailer_id": "R001"}).json()
    assert d["ended"] and "Do-Not-Call" in d["error"]


def test_hangup_mid_order_creates_callback(client):
    cid = client.post("/api/call/start", json={"retailer_id": "R064"}).json()["call_id"]
    client.post("/api/turn", json={"call_id": cid, "text": "haan"})
    client.post("/api/turn", json={"call_id": cid, "text": "12 bhej do"})
    d = client.post(f"/api/call/{cid}/hangup").json()
    assert d["order"] is None and d["state"]["outcome"] == "callback"
    assert (config.TASKS_DIR / "callbacks.csv").exists()


def test_errors(client, monkeypatch):
    assert client.post("/api/turn", json={"call_id": "nope", "text": "hi"}).status_code == 404
    assert client.post("/api/call/start", json={"retailer_id": "R999"}).status_code == 404
    assert client.post("/api/call/start", json={"retailer_id": "R064", "hindi_script": "x"}).status_code == 422
    assert client.get("/api/orders/..%2F..%2Fetc").status_code == 404
    monkeypatch.setattr(config, "GROQ_API_KEY", "")
    r = client.post("/api/stt", files={"audio": ("a.webm", b"123", "audio/webm")})
    assert r.status_code == 503


def test_oms_endpoint_is_idempotent(client):
    order = {"order_id": "ORD-X", "idempotency_key": "K1", "retailer_id": "R064", "distributor_id": "D007",
             "lines": [{"sku_id": "P001", "qty_units": 2}], "total_value_inr": 352,
             "confirmation": {"status": "CONFIRMED"}}
    first = client.post("/oms/orders", json=order)
    again = client.post("/oms/orders", json=order)
    assert first.status_code == 201 and again.status_code == 200 and again.json()["duplicate"]
    assert first.json()["oms_ref"] == again.json()["oms_ref"]
    assert client.post("/oms/orders", json={"order_id": "bad"}).status_code == 422


def test_live_calls_are_never_dropped_at_capacity(client, monkeypatch):
    """At the line limit a new call is refused; calls in progress keep working. Ended calls make room."""
    monkeypatch.setattr(config, "MAX_LIVE_CALLS", 2)
    a = client.post("/api/call/start", json={"retailer_id": "R064"}).json()["call_id"]
    b = client.post("/api/call/start", json={"retailer_id": "R027"}).json()["call_id"]
    busy = client.post("/api/call/start", json={"retailer_id": "R069"})
    assert busy.status_code == 503 and "busy" in busy.json()["detail"]
    assert client.post("/api/turn", json={"call_id": a, "text": "हाँ जी"}).status_code == 200
    assert client.post("/api/turn", json={"call_id": b, "text": "हाँ जी"}).status_code == 200
    client.post(f"/api/call/{a}/hangup")                     # an ended call frees its line
    assert client.post("/api/call/start", json={"retailer_id": "R069"}).status_code == 200
    assert client.post("/api/turn", json={"call_id": b, "text": "ek darjan bhej do"}).status_code == 200


def test_idle_calls_are_cleared(client, monkeypatch):
    monkeypatch.setattr(config, "MAX_LIVE_CALLS", 1)
    a = client.post("/api/call/start", json={"retailer_id": "R064"}).json()["call_id"]
    server._calls[a].touched -= config.SESSION_IDLE_S + 1     # the browser went away long ago
    assert client.post("/api/call/start", json={"retailer_id": "R027"}).status_code == 200
    assert client.post("/api/turn", json={"call_id": a, "text": "hello"}).status_code == 404
