"""In-memory metrics with latency percentiles from recorded samples."""

from __future__ import annotations

import math
import threading
from collections import defaultdict


def percentile(samples: list[float], pct: float) -> float | None:
    if not samples:
        return None
    ordered = sorted(samples)
    rank = max(1, math.ceil(pct / 100.0 * len(ordered)))
    return ordered[min(rank, len(ordered)) - 1]


def latency_summary(samples: list[float]) -> dict:
    if not samples:
        return {"count": 0, "avg_ms": None, "p50_ms": None, "p95_ms": None, "p99_ms": None}
    return {
        "count": len(samples),
        "avg_ms": round(sum(samples) / len(samples), 2),
        "p50_ms": round(percentile(samples, 50), 2),
        "p95_ms": round(percentile(samples, 95), 2),
        "p99_ms": round(percentile(samples, 99), 2),
    }


class Metrics:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.requests_total = 0
        self.requests_succeeded = 0
        self.requests_failed = 0
        self.failovers = 0
        self._provider_attempts: dict[str, int] = defaultdict(int)
        self._provider_successes: dict[str, int] = defaultdict(int)
        self._provider_failures: dict[str, int] = defaultdict(int)
        self._provider_latency: dict[str, list[float]] = defaultdict(list)
        self._request_latency: list[float] = []

    def record_provider_attempt(self, provider: str) -> None:
        with self._lock:
            self._provider_attempts[provider] += 1

    def record_provider_success(self, provider: str, latency_ms: float) -> None:
        with self._lock:
            self._provider_successes[provider] += 1
            self._provider_latency[provider].append(latency_ms)

    def record_provider_failure(self, provider: str) -> None:
        with self._lock:
            self._provider_failures[provider] += 1

    def record_request(self, *, success: bool, failover: bool, latency_ms: float) -> None:
        with self._lock:
            self.requests_total += 1
            if success:
                self.requests_succeeded += 1
            else:
                self.requests_failed += 1
            if failover:
                self.failovers += 1
            self._request_latency.append(latency_ms)

    def snapshot(self) -> dict:
        with self._lock:
            providers = {}
            names = (
                set(self._provider_attempts)
                | set(self._provider_successes)
                | set(self._provider_failures)
            )
            for name in sorted(names):
                providers[name] = {
                    "attempts": self._provider_attempts[name],
                    "successes": self._provider_successes[name],
                    "failures": self._provider_failures[name],
                    "latency": latency_summary(list(self._provider_latency[name])),
                }
            total = self.requests_total
            return {
                "requests_total": total,
                "requests_succeeded": self.requests_succeeded,
                "requests_failed": self.requests_failed,
                "success_rate": round(self.requests_succeeded / total, 4) if total else None,
                "failovers": self.failovers,
                "request_latency": latency_summary(list(self._request_latency)),
                "providers": providers,
            }
