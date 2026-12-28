"""Circuit breaker: closed -> open -> half-open -> closed."""

from __future__ import annotations

import threading
import time
from enum import Enum
from typing import Callable


class BreakerState(str, Enum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


class CircuitBreaker:
    """Thread-safe breaker with a single half-open probe.

    After ``failure_threshold`` consecutive retryable failures the breaker
    opens and calls are rejected immediately (so traffic fails over without
    paying the dead provider's latency). After ``cooldown_seconds`` one probe
    call is allowed through (half-open); success closes the breaker, failure
    re-opens it for another cooldown.
    """

    def __init__(
        self,
        failure_threshold: int = 3,
        cooldown_seconds: float = 5.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if failure_threshold < 1:
            raise ValueError("failure_threshold must be >= 1")
        if cooldown_seconds < 0:
            raise ValueError("cooldown_seconds must be >= 0")
        self.failure_threshold = failure_threshold
        self.cooldown_seconds = cooldown_seconds
        self._clock = clock
        self._lock = threading.Lock()
        self._state = BreakerState.CLOSED
        self._consecutive_failures = 0
        self._opened_at: float | None = None
        self._probe_in_flight = False
        self.total_opens = 0

    @property
    def state(self) -> BreakerState:
        with self._lock:
            return self._effective_state_locked()

    @property
    def consecutive_failures(self) -> int:
        with self._lock:
            return self._consecutive_failures

    def _effective_state_locked(self) -> BreakerState:
        if (
            self._state is BreakerState.OPEN
            and self._opened_at is not None
            and self._clock() - self._opened_at >= self.cooldown_seconds
        ):
            self._state = BreakerState.HALF_OPEN
            self._probe_in_flight = False
        return self._state

    def allow_request(self) -> bool:
        """Return True if a call may proceed; reserves the half-open probe."""
        with self._lock:
            state = self._effective_state_locked()
            if state is BreakerState.CLOSED:
                return True
            if state is BreakerState.OPEN:
                return False
            # Half-open: exactly one probe at a time.
            if self._probe_in_flight:
                return False
            self._probe_in_flight = True
            return True

    def record_success(self) -> None:
        with self._lock:
            self._state = BreakerState.CLOSED
            self._consecutive_failures = 0
            self._opened_at = None
            self._probe_in_flight = False

    def record_failure(self) -> None:
        with self._lock:
            self._consecutive_failures += 1
            self._probe_in_flight = False
            if (
                self._state is BreakerState.HALF_OPEN
                or self._consecutive_failures >= self.failure_threshold
            ):
                if self._state is not BreakerState.OPEN:
                    self.total_opens += 1
                self._state = BreakerState.OPEN
                self._opened_at = self._clock()

    def snapshot(self) -> dict:
        with self._lock:
            state = self._effective_state_locked()
            return {
                "state": state.value,
                "consecutive_failures": self._consecutive_failures,
                "failure_threshold": self.failure_threshold,
                "cooldown_seconds": self.cooldown_seconds,
                "total_opens": self.total_opens,
            }
