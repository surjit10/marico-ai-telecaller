"""Where live-call state lives: this process (default) or Redis, shared by every server process.

STATE_BACKEND=memory  One server process. Calls live in its memory; stock and order numbers are guarded by
                      in-process locks. Simple, and what the prototype runs on by default.
STATE_BACKEND=redis   Any number of server processes behind a load balancer. After every turn the call is saved
                      to Redis, so if a server crashes, any other server continues the call from the last turn.
                      What must happen exactly once is enforced in Redis, not in one process:
                        - a retried turn (same call_id + turn_id) returns the saved reply; the tools do not run
                          again, so an item is never added twice;
                        - a call is served by one process at a time (a lock with a heartbeat: if its holder
                          crashes, the lock expires within LOCK_TTL_MS and another process takes over);
                        - stock is reserved with one atomic Redis script, once per call, so two servers can never
                          sell the same last units and a replayed confirmation reserves nothing new;
                        - each call gets one order number, however often its confirmation is replayed.

Live calls are kept for CALL_TTL_S after their last turn. Confirmed orders are written to the order store
(files here; a database in production): Redis is the working memory, not the system of record.
"""
from __future__ import annotations

import io
import json
import pickle
import threading
import time
import uuid
from contextlib import contextmanager

from app import config

LOCK_TTL_MS = 5000          # a crashed server's lock expires within this
LOCK_WAIT_S = 20            # how long a request waits for another server to finish the same call's turn
CALL_TTL_S = 3600           # live-call state is dropped an hour after its last turn
REPLY_TTL_S = 3600          # saved replies, for retried turns

# Reserve all lines or none, at most once per call. KEYS[1] = this call's reservation marker, KEYS[2..] = reserved
# counters per SKU; ARGV = stock, qty for each SKU. Returns {} or {"<index>": available} for the short lines.
_RESERVE = """
if redis.call('EXISTS', KEYS[1]) == 1 then return '{}' end
local short = {}
local found = false
for i = 2, #KEYS do
  local stock = tonumber(ARGV[(i - 2) * 2 + 1])
  local qty = tonumber(ARGV[(i - 2) * 2 + 2])
  local reserved = tonumber(redis.call('GET', KEYS[i]) or '0')
  if qty > stock - reserved then
    short[tostring(i - 1)] = math.max(0, stock - reserved)
    found = true
  end
end
if found then return cjson.encode(short) end
for i = 2, #KEYS do redis.call('INCRBY', KEYS[i], tonumber(ARGV[(i - 2) * 2 + 2])) end
redis.call('SET', KEYS[1], '1')
return '{}'
"""
_EXTEND = "if redis.call('GET', KEYS[1]) == ARGV[1] then return redis.call('PEXPIRE', KEYS[1], ARGV[2]) end return 0"
_RELEASE = "if redis.call('GET', KEYS[1]) == ARGV[1] then return redis.call('DEL', KEYS[1]) end return 0"


class CallBusy(Exception):
    """Another server is still working on this call's previous turn."""


class _Pickler(pickle.Pickler):
    """The data store is shared reference data, not call state: it is saved as a reference, not copied."""

    def persistent_id(self, obj):
        from app.data_store import DataStore
        return "store" if isinstance(obj, DataStore) else None


class _Unpickler(pickle.Unpickler):
    def persistent_load(self, pid):
        if pid == "store":
            from app.data_store import get_store
            return get_store()
        raise pickle.UnpicklingError(f"unknown reference {pid}")


def dump_agent(agent) -> bytes:
    buf = io.BytesIO()
    _Pickler(buf, protocol=pickle.HIGHEST_PROTOCOL).dump(agent)
    return buf.getvalue()


def load_agent(blob: bytes):
    # Only this application writes these keys; Redis must not be reachable by anyone else (private network).
    return _Unpickler(io.BytesIO(blob)).load()


class RedisState:
    def __init__(self, client=None, prefix: str | None = None):
        if client is None:
            import redis
            client = redis.Redis.from_url(config.REDIS_URL)
        self.r = client
        self.p = prefix if prefix is not None else config.REDIS_PREFIX
        self._reserve = self.r.register_script(_RESERVE)
        self._extend = self.r.register_script(_EXTEND)
        self._release = self.r.register_script(_RELEASE)

    def k(self, *parts: str) -> str:
        return self.p + ":".join(parts)

    # ------------------------------------------------------------------ calls
    def save_call(self, call_id: str, agent, turn_id: str | None = None, reply: dict | None = None) -> None:
        """Save the call and, in the same transaction, the reply to this turn (for retries)."""
        pipe = self.r.pipeline(transaction=True)
        pipe.set(self.k("call", call_id), dump_agent(agent), ex=CALL_TTL_S)
        if turn_id is not None and reply is not None:
            pipe.set(self.k("reply", call_id, str(turn_id)), json.dumps(reply, ensure_ascii=False, default=str),
                     ex=REPLY_TTL_S)
        pipe.execute()

    def load_call(self, call_id: str):
        blob = self.r.get(self.k("call", call_id))
        return load_agent(blob) if blob else None

    def saved_reply(self, call_id: str, turn_id: str | None) -> dict | None:
        if turn_id is None:
            return None
        raw = self.r.get(self.k("reply", call_id, str(turn_id)))
        return json.loads(raw) if raw else None

    def live_calls(self) -> int:
        return sum(1 for _ in self.r.scan_iter(match=self.k("call", "*"), count=500))

    @contextmanager
    def call_lock(self, call_id: str, wait_s: float = LOCK_WAIT_S):
        """One process at a time per call. The holder renews the lock every LOCK_TTL_MS/3; if it dies, the lock
        expires and a retry on another server goes ahead."""
        key, token = self.k("lock", call_id), uuid.uuid4().hex
        deadline = time.monotonic() + wait_s
        while not self.r.set(key, token, nx=True, px=LOCK_TTL_MS):
            if time.monotonic() > deadline:
                raise CallBusy(call_id)
            time.sleep(0.05)
        stop = threading.Event()

        def heartbeat():
            while not stop.wait(LOCK_TTL_MS / 3000):
                self._extend(keys=[key], args=[token, LOCK_TTL_MS])

        beat = threading.Thread(target=heartbeat, daemon=True)
        beat.start()
        try:
            yield
        finally:
            stop.set()
            self._release(keys=[key], args=[token])

    # ------------------------------------------------------------------ stock and order numbers
    def _reserved_key(self, distributor_id: str, sku_id: str) -> str:
        # {distributor} is a hash tag: one distributor's keys share a Redis Cluster slot, so the script stays atomic
        return self.k("reserved", "{" + distributor_id + "}", sku_id)

    def reserved(self, distributor_id: str, sku_id: str) -> int:
        return int(self.r.get(self._reserved_key(distributor_id, sku_id)) or 0)

    def reserve(self, distributor_id: str, lines: dict[str, int], stock: dict[str, int],
                owner: str) -> tuple[bool, dict[str, int]]:
        skus = list(lines)
        keys = [self.k("reservation", "{" + distributor_id + "}", owner)] + [self._reserved_key(distributor_id, s)
                                                                            for s in skus]
        args = [v for s in skus for v in (int(stock.get(s, 0)), int(lines[s]))]
        short = json.loads(self._reserve(keys=keys, args=args) or "{}")
        if not short:
            return True, {}
        return False, {skus[int(i) - 1]: int(v) for i, v in short.items()}

    def order_id_for_call(self, call_id: str, prefix: str) -> str:
        """The same order number every time a call's confirmation runs; new numbers never reuse a saved one."""
        ids = self.k("order_ids")
        existing = self.r.hget(ids, call_id)
        if existing:
            return existing.decode() if isinstance(existing, bytes) else existing
        while True:
            seq = self.r.incr(self.k("order_seq", prefix))
            candidate = f"{prefix}{seq:04d}"
            if not (config.ORDERS_DIR / f"{candidate}.json").exists():
                break
        if self.r.hsetnx(ids, call_id, candidate):
            return candidate
        existing = self.r.hget(ids, call_id)
        return existing.decode() if isinstance(existing, bytes) else existing

    def reset(self) -> None:
        """Clear every key under this prefix (tests and demos)."""
        for key in self.r.scan_iter(match=self.p + "*", count=1000):
            self.r.delete(key)


_shared: RedisState | None = None
_shared_lock = threading.Lock()


def shared() -> RedisState | None:
    """The Redis state when STATE_BACKEND=redis, else None (memory mode)."""
    global _shared
    if config.STATE_BACKEND != "redis":
        return None
    with _shared_lock:
        if _shared is None:
            _shared = RedisState()
        return _shared
