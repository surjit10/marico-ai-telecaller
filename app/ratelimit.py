"""Request rate limiter (token bucket) shared by all calls in a process.

At scale the bottleneck is not servers but the model, speech and telephony providers' per-minute limits. The
campaign runner dials only as fast as those limits allow: every model request takes a token first, so a busy
calling window queues requests instead of getting them rejected. In production the bucket lives in Redis so every
server shares one budget per provider; the logic is the same.
"""
from __future__ import annotations

import threading
import time


class RateLimiter:
    def __init__(self, per_minute: float, burst: float | None = None):
        self.rate = per_minute / 60.0                    # tokens per second
        self.capacity = burst if burst is not None else max(1.0, per_minute / 6)   # up to 10 s of burst
        self.tokens = self.capacity
        self.updated = time.monotonic()
        self.lock = threading.Lock()
        self.waited_s = 0.0
        self.requests = 0

    def acquire(self) -> float:
        """Block until a request may go out. Returns how long it waited."""
        if self.rate <= 0:
            return 0.0
        start = time.monotonic()
        while True:
            with self.lock:
                now = time.monotonic()
                self.tokens = min(self.capacity, self.tokens + (now - self.updated) * self.rate)
                self.updated = now
                if self.tokens >= 1:
                    self.tokens -= 1
                    self.requests += 1
                    waited = now - start
                    self.waited_s += waited
                    return waited
                need = (1 - self.tokens) / self.rate
            time.sleep(min(need, 0.25))


class LimitedLLM:
    """Wraps a model client so each request takes a token first."""

    def __init__(self, llm, limiter: RateLimiter):
        self.llm, self.limiter = llm, limiter
        self.provider, self.model = getattr(llm, "provider", "?"), getattr(llm, "model", "?")

    def chat(self, *args, **kwargs):
        self.limiter.acquire()
        return self.llm.chat(*args, **kwargs)
