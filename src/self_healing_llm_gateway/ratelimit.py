"""Per-client token-bucket rate limiting.

One bucket per client key (API key header value hashed by the caller, or
remote address). Buckets refill continuously; a rejected request gets the
seconds until one token is available so the API can send Retry-After.
"""
from __future__ import annotations
import threading, time
from .errors import ValidationError

class RateLimitError(Exception):
    status = 429
    code = "rate_limited"
    def __init__(self, retry_after_seconds: float):
        super().__init__("rate limit exceeded")
        self.retry_after_seconds = max(1, int(retry_after_seconds + 0.999))

class TokenBucketLimiter:
    def __init__(self, requests_per_minute: int = 120, *, clock=time.monotonic):
        if requests_per_minute < 1:
            raise ValidationError("requests_per_minute must be >= 1")
        self.capacity = float(requests_per_minute)
        self.refill_per_second = requests_per_minute / 60.0
        self._clock = clock
        self._buckets: dict[str, tuple[float, float]] = {}
        self._lock = threading.Lock()
        self.rejected = 0

    def allow(self, client_key: str) -> None:
        """Consume one token or raise RateLimitError."""
        now = self._clock()
        with self._lock:
            tokens, updated = self._buckets.get(client_key, (self.capacity, now))
            tokens = min(self.capacity, tokens + (now - updated) * self.refill_per_second)
            if tokens < 1.0:
                self._buckets[client_key] = (tokens, now)
                self.rejected += 1
                raise RateLimitError((1.0 - tokens) / self.refill_per_second)
            self._buckets[client_key] = (tokens - 1.0, now)

    def snapshot(self) -> dict:
        return {"requests_per_minute": int(self.capacity),
                "tracked_clients": len(self._buckets), "rejected": self.rejected}
