"""Crash-recovery demo: two server processes share call state in Redis; one is killed in the middle of a turn
and the call finishes on the other, with nothing added or ordered twice.

    docker run -d --rm --name telecaller-redis -p 6379:6379 redis:7-alpine
    .venv/bin/python scripts/crash_demo.py

Uses a stand-in model (scripts/stub_model.py): no API key, no quota. Writes to a temporary output folder.
"""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
PORTS = (8101, 8102)
PREFIX = "crashdemo:"


def serve(port: int) -> None:
    """Child process: one server, shared state in Redis, stand-in model that takes 1.5 s per request."""
    from scripts import stub_model
    stub_model.install(latency_s=1.5)
    import uvicorn
    from app.server import app
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


def main() -> int:
    import httpx
    import redis

    url = os.environ.get("REDIS_URL", "redis://localhost:6379/0")
    try:
        redis.Redis.from_url(url).ping()
    except redis.RedisError:
        print(f"Redis is not reachable at {url}. Start it with:\n"
              "  docker run -d --rm --name telecaller-redis -p 6379:6379 redis:7-alpine")
        return 1
    out_dir = tempfile.mkdtemp(prefix="crashdemo-")
    env = {**os.environ, "STATE_BACKEND": "redis", "REDIS_URL": url, "REDIS_PREFIX": PREFIX, "OUTPUT_DIR": out_dir}
    os.environ.update(env)
    from app import state
    state.RedisState().reset()

    procs = {p: subprocess.Popen([sys.executable, __file__, "--serve", str(p)], env=env, cwd=ROOT) for p in PORTS}
    a, b = (f"http://127.0.0.1:{p}" for p in PORTS)
    try:
        for base in (a, b):
            for _ in range(100):
                try:
                    httpx.get(f"{base}/api/health", timeout=1)
                    break
                except httpx.HTTPError:
                    time.sleep(0.2)
        ok = True

        def check(label: str, cond: bool) -> None:
            nonlocal ok
            ok &= cond
            print(f"  {'PASS' if cond else 'FAIL'}  {label}")

        print("1. Call starts on server A (port 8101); the retailer confirms the shop.")
        start = httpx.post(f"{a}/api/call/start", json={"retailer_id": "R064"}, timeout=30).json()
        cid = start["call_id"]
        httpx.post(f"{a}/api/turn", json={"call_id": cid, "text": "हाँ जी", "turn_id": "1"}, timeout=60)

        print("2. Retailer: 'ek darjan bhej do'. Server A adds 12 to the cart, then is killed mid-turn.")
        failed = {}

        def send_to_a():
            try:
                httpx.post(f"{a}/api/turn", json={"call_id": cid, "text": "ek darjan bhej do", "turn_id": "2"},
                           timeout=60)
            except httpx.HTTPError as exc:
                failed["error"] = type(exc).__name__

        t = threading.Thread(target=send_to_a)
        t.start()
        time.sleep(2.5)                                       # A has run the add, not yet finished the turn
        procs[PORTS[0]].send_signal(signal.SIGKILL)
        t.join()
        check(f"server A died during the turn ({failed.get('error', 'no error')})", bool(failed))

        print("3. The console retries the same turn (turn_id 2) on server B.")
        t0 = time.perf_counter()
        t2 = httpx.post(f"{b}/api/turn", json={"call_id": cid, "text": "ek darjan bhej do", "turn_id": "2"},
                        timeout=60).json()
        print(f"     server B answered in {time.perf_counter() - t0:.1f} s "
              "(waits for A's lock to expire, then runs the turn from the last saved state)")
        check("cart has 12 Parachute 500 ml, not 24", t2["state"]["cart"][0]["qty"] == 12)

        print("4. The same turn arrives again (a double send).")
        again = httpx.post(f"{b}/api/turn", json={"call_id": cid, "text": "ek darjan bhej do", "turn_id": "2"},
                           timeout=60).json()
        check("answered from the saved reply; cart still 12", again == t2 and again["state"]["cart"][0]["qty"] == 12)

        print("5. Retailer confirms on server B.")
        t3 = httpx.post(f"{b}/api/turn", json={"call_id": cid, "text": "haan kar do", "turn_id": "3"},
                        timeout=60).json()
        order = t3.get("order") or {}
        check(f"order placed: {order.get('order_id')}, Rs {order.get('total_value_inr')}",
              t3.get("ended") and order.get("total_value_inr") == 12 * 176)
        files = list(Path(out_dir, "orders").glob("ORD-*.json"))
        check(f"exactly one order file ({len(files)})", len(files) == 1)
        check("stock reserved once: 12 units of P001 at D007", state.RedisState().reserved("D007", "P001") == 12)
        print("\nRESULT:", "all checks passed" if ok else "some checks FAILED", f"(outputs in {out_dir})")
        return 0 if ok else 1
    finally:
        for p in procs.values():
            if p.poll() is None:
                p.terminate()
        state.RedisState().reset()


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--serve":
        serve(int(sys.argv[2]))
    else:
        sys.exit(main())
