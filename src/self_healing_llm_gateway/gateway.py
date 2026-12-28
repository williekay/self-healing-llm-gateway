"""The failover engine: provider chain + timeout + retries + breakers."""

from __future__ import annotations

import json
import logging
import threading
import time
from dataclasses import dataclass, field

from .breaker import CircuitBreaker
from .metrics import Metrics
from .providers import ProviderError, ProviderResponse, ProviderTimeout

logger = logging.getLogger("self_healing_llm_gateway")


def log_event(event: str, **fields) -> None:
    logger.info(json.dumps({"event": event, **fields}))


@dataclass
class GatewayResult:
    response: ProviderResponse
    provider: str
    failover: bool
    attempts: list[dict] = field(default_factory=list)
    latency_ms: float = 0.0


class GatewayClientError(Exception):
    """Non-retryable provider 4xx, passed back to the client as-is."""

    def __init__(self, status: int, message: str, provider: str):
        super().__init__(message)
        self.status = status
        self.provider = provider


class GatewayUnavailable(Exception):
    def __init__(self, attempts: list[dict]):
        super().__init__("all providers unavailable")
        self.attempts = attempts


@dataclass
class ProviderSlot:
    provider: object  # MockProvider | OpenAICompatibleProvider
    breaker: CircuitBreaker

    @property
    def name(self) -> str:
        return self.provider.name


class Gateway:
    def __init__(
        self,
        providers: list,
        *,
        timeout_seconds: float = 2.0,
        max_attempts_per_provider: int = 2,
        retry_backoff_seconds: float = 0.05,
        failure_threshold: int = 3,
        cooldown_seconds: float = 5.0,
        metrics: Metrics | None = None,
    ) -> None:
        if not providers:
            raise ValueError("at least one provider is required")
        self.slots = [
            ProviderSlot(p, CircuitBreaker(failure_threshold, cooldown_seconds))
            for p in providers
        ]
        self.timeout_seconds = timeout_seconds
        self.max_attempts_per_provider = max(1, max_attempts_per_provider)
        self.retry_backoff_seconds = retry_backoff_seconds
        self.metrics = metrics or Metrics()

    def provider_by_name(self, name: str):
        for slot in self.slots:
            if slot.name == name:
                return slot.provider
        return None

    def _call_with_timeout(self, provider, request: dict) -> ProviderResponse:
        """Run the provider call in a daemon thread so a hung provider can be
        abandoned at the timeout instead of blocking the request forever."""
        outcome: dict = {}

        def run() -> None:
            try:
                outcome["response"] = provider.complete(request, self.timeout_seconds)
            except BaseException as exc:  # noqa: BLE001 - re-raised below
                outcome["error"] = exc

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        thread.join(self.timeout_seconds)
        if thread.is_alive():
            raise ProviderTimeout(
                f"{provider.name} did not respond within {self.timeout_seconds}s"
            )
        if "error" in outcome:
            raise outcome["error"]
        return outcome["response"]

    def complete(self, request: dict) -> GatewayResult:
        started = time.perf_counter()
        attempts: list[dict] = []
        primary_name = self.slots[0].name
        try:
            for slot in self.slots:
                if not slot.breaker.allow_request():
                    attempts.append({"provider": slot.name, "outcome": "circuit_open"})
                    log_event("provider_skipped_circuit_open", provider=slot.name)
                    continue
                for attempt in range(1, self.max_attempts_per_provider + 1):
                    self.metrics.record_provider_attempt(slot.name)
                    attempt_started = time.perf_counter()
                    try:
                        response = self._call_with_timeout(slot.provider, request)
                    except ProviderError as exc:
                        latency_ms = (time.perf_counter() - attempt_started) * 1000
                        attempts.append(
                            {
                                "provider": slot.name,
                                "attempt": attempt,
                                "outcome": "error",
                                "status": exc.status,
                                "error": str(exc),
                                "latency_ms": round(latency_ms, 2),
                            }
                        )
                        if not exc.retryable:
                            # Bad request, not a sick provider: do not fail
                            # over, do not trip the breaker.
                            raise GatewayClientError(exc.status, str(exc), slot.name)
                        self.metrics.record_provider_failure(slot.name)
                        slot.breaker.record_failure()
                        log_event(
                            "provider_failure",
                            provider=slot.name,
                            attempt=attempt,
                            status=exc.status,
                            error=str(exc),
                            breaker_state=slot.breaker.state.value,
                        )
                        if slot.breaker.state.value == "open":
                            break
                        if attempt < self.max_attempts_per_provider:
                            time.sleep(self.retry_backoff_seconds * attempt)
                        continue
                    latency_ms = (time.perf_counter() - attempt_started) * 1000
                    slot.breaker.record_success()
                    self.metrics.record_provider_success(slot.name, latency_ms)
                    attempts.append(
                        {
                            "provider": slot.name,
                            "attempt": attempt,
                            "outcome": "success",
                            "latency_ms": round(latency_ms, 2),
                        }
                    )
                    failover = slot.name != primary_name
                    total_ms = (time.perf_counter() - started) * 1000
                    if failover:
                        log_event(
                            "failover_served",
                            primary=primary_name,
                            served_by=slot.name,
                            attempts=len(attempts),
                        )
                    self.metrics.record_request(
                        success=True, failover=failover, latency_ms=total_ms
                    )
                    return GatewayResult(
                        response=response,
                        provider=slot.name,
                        failover=failover,
                        attempts=attempts,
                        latency_ms=round(total_ms, 2),
                    )
            raise GatewayUnavailable(attempts)
        except (GatewayClientError, GatewayUnavailable):
            total_ms = (time.perf_counter() - started) * 1000
            self.metrics.record_request(success=False, failover=False, latency_ms=total_ms)
            raise

    def health(self) -> dict:
        providers = []
        any_closed = False
        for slot in self.slots:
            snap = slot.breaker.snapshot()
            if snap["state"] == "closed":
                any_closed = True
            entry = {"name": slot.name, "breaker": snap}
            mode = getattr(slot.provider, "mode", None)
            if mode is not None:
                entry["mode"] = mode
            providers.append(entry)
        primary_state = providers[0]["breaker"]["state"]
        status = "ok" if primary_state == "closed" else ("degraded" if any_closed else "down")
        return {"status": status, "providers": providers}
