"""STATE_BACKEND=redis: calls survive a server change, retried turns never run twice, stock is never oversold
across servers, one order number per call. Uses fakeredis (no Redis server, no API key)."""
import threading

import pytest
from fastapi.testclient import TestClient

fakeredis = pytest.importorskip("fakeredis")

from app import config, server, state  # noqa: E402
from app.data_store import get_store  # noqa: E402
from scripts import stub_model  # noqa: E402


@pytest.fixture
def redis_mode(monkeypatch):
    """Two 'servers' sharing one Redis: each RedisState below is what a separate process would hold."""
    fake = fakeredis.FakeServer()
    monkeypatch.setattr(config, "STATE_BACKEND", "redis")
    shared = state.RedisState(fakeredis.FakeRedis(server=fake), prefix="test:")
    monkeypatch.setattr(state, "_shared", shared)
    from app import agent as agent_mod
    monkeypatch.setattr(agent_mod, "make_llm", lambda *a, **k: stub_model.StubSalesLLM())
    monkeypatch.setattr(agent_mod, "make_fallback_chain", lambda: [])
    yield fake
    state._shared = None


@pytest.fixture
def client(redis_mode):
    server._calls.clear()
    return TestClient(server.app)


def turn(client, cid, text, turn_id):
    return client.post("/api/turn", json={"call_id": cid, "text": text, "turn_id": turn_id}).json()


def test_call_lives_in_redis_not_in_the_process(client):
    cid = client.post("/api/call/start", json={"retailer_id": "R064"}).json()["call_id"]
    assert not server._calls                                  # nothing kept in this process
    assert state.shared().load_call(cid).session.retailer["retailer_id"] == "R064"


def test_call_continues_on_another_server(client, redis_mode, monkeypatch):
    cid = client.post("/api/call/start", json={"retailer_id": "R064"}).json()["call_id"]
    turn(client, cid, "हाँ जी", "1")
    # "server B": a fresh connection to the same Redis, nothing in memory
    monkeypatch.setattr(state, "_shared", state.RedisState(fakeredis.FakeRedis(server=redis_mode), prefix="test:"))
    t2 = turn(client, cid, "ek darjan bhej do", "2")
    assert t2["state"]["cart"][0]["qty"] == 12
    t3 = turn(client, cid, "haan kar do", "3")
    assert t3["ended"] and t3["order"]["total_value_inr"] == 12 * 176


def test_retried_turn_is_answered_not_run_again(client):
    cid = client.post("/api/call/start", json={"retailer_id": "R064"}).json()["call_id"]
    turn(client, cid, "हाँ जी", "1")
    first = turn(client, cid, "ek darjan bhej do", "2")
    again = turn(client, cid, "ek darjan bhej do", "2")       # the browser retried the same turn
    assert again == first
    agent = state.shared().load_call(cid)
    assert agent.session.order.cart.lines["P001"].qty_units == 12            # not 24
    assert sum(1 for m in agent.messages if m["role"] == "user" and "darjan" in m["content"]) == 1


def test_confirmation_replayed_after_a_crash_makes_one_order(client):
    """A crash after the order was written but before the call was saved: the turn runs again from the saved
    state. Same order number, stock reserved once, one CSV row."""
    cid = client.post("/api/call/start", json={"retailer_id": "R064"}).json()["call_id"]
    turn(client, cid, "हाँ जी", "1")
    turn(client, cid, "ek darjan bhej do", "2")
    before = state.shared().load_call(cid)                   # the state saved before the crash
    t3 = turn(client, cid, "haan kar do", "3")
    state.shared().save_call(cid, before)                    # simulate: the save after turn 3 never happened
    replay = turn(client, cid, "haan kar do", "3b")          # retry lands on another server
    assert replay["order"]["order_id"] == t3["order"]["order_id"]
    assert state.shared().reserved("D007", "P001") == 12
    rows = (config.ORDERS_DIR / "orders.csv").read_text().strip().splitlines()
    assert len(rows) == 2                                     # header + one line


def test_stock_is_never_oversold_across_servers(redis_mode):
    """Twenty calls on two 'servers' race for the same SKU; only what is in stock is reserved."""
    servers = [state.RedisState(fakeredis.FakeRedis(server=redis_mode), prefix="race:") for _ in range(2)]
    stock = {"P001": 26}
    results = []

    def buy(i):
        results.append(servers[i % 2].reserve("D007", {"P001": 5}, stock, owner=f"CALL-{i}")[0])

    threads = [threading.Thread(target=buy, args=(i,)) for i in range(20)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert results.count(True) == 5 and servers[0].reserved("D007", "P001") == 25


def test_reservation_is_once_per_call(redis_mode):
    s = state.RedisState(fakeredis.FakeRedis(server=redis_mode), prefix="once:")
    assert s.reserve("D007", {"P001": 5}, {"P001": 26}, owner="CALL-1") == (True, {})
    assert s.reserve("D007", {"P001": 5}, {"P001": 26}, owner="CALL-1") == (True, {})
    assert s.reserved("D007", "P001") == 5
    ok, short = s.reserve("D007", {"P001": 30}, {"P001": 26}, owner="CALL-2")
    assert not ok and short == {"P001": 21}


def test_one_order_number_per_call(redis_mode):
    s = state.RedisState(fakeredis.FakeRedis(server=redis_mode), prefix="ids:")
    a1 = s.order_id_for_call("CALL-A", "ORD-20261120-R064-")
    b = s.order_id_for_call("CALL-B", "ORD-20261120-R064-")
    assert s.order_id_for_call("CALL-A", "ORD-20261120-R064-") == a1 != b


def test_lock_held_by_a_crashed_server_expires(redis_mode, monkeypatch):
    monkeypatch.setattr(state, "LOCK_TTL_MS", 300)
    s = state.RedisState(fakeredis.FakeRedis(server=redis_mode), prefix="lock:")
    s.r.set(s.k("lock", "CALL-X"), "dead-server", px=300)     # the holder died without releasing it
    with pytest.raises(state.CallBusy):
        with s.call_lock("CALL-X", wait_s=0.1):
            pass
    with s.call_lock("CALL-X", wait_s=2):                     # taken over once it expires
        assert s.r.get(s.k("lock", "CALL-X")) != b"dead-server"


def test_live_lock_is_renewed_while_the_turn_runs(redis_mode, monkeypatch):
    import time
    monkeypatch.setattr(state, "LOCK_TTL_MS", 300)
    s = state.RedisState(fakeredis.FakeRedis(server=redis_mode), prefix="beat:")
    with s.call_lock("CALL-Y"):
        time.sleep(0.8)                                        # longer than the TTL: the heartbeat keeps it
        with pytest.raises(state.CallBusy):
            with s.call_lock("CALL-Y", wait_s=0.1):
                pass


def test_saved_call_keeps_the_shared_data_store_by_reference(redis_mode):
    from app.agent import Agent
    agent = Agent("R064", log=False)
    blob = state.dump_agent(agent)
    assert len(blob) < 200_000
    assert state.load_agent(blob).store is get_store()
