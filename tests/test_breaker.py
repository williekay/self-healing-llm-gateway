import unittest

from self_healing_llm_gateway.breaker import BreakerState, CircuitBreaker


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class CircuitBreakerTests(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.breaker = CircuitBreaker(
            failure_threshold=3, cooldown_seconds=10.0, clock=self.clock
        )

    def test_starts_closed_and_allows_requests(self):
        self.assertEqual(self.breaker.state, BreakerState.CLOSED)
        self.assertTrue(self.breaker.allow_request())

    def test_opens_after_threshold_consecutive_failures(self):
        for _ in range(2):
            self.breaker.record_failure()
            self.assertEqual(self.breaker.state, BreakerState.CLOSED)
        self.breaker.record_failure()
        self.assertEqual(self.breaker.state, BreakerState.OPEN)
        self.assertFalse(self.breaker.allow_request())

    def test_success_resets_consecutive_failures(self):
        self.breaker.record_failure()
        self.breaker.record_failure()
        self.breaker.record_success()
        self.assertEqual(self.breaker.consecutive_failures, 0)
        self.breaker.record_failure()
        self.breaker.record_failure()
        self.assertEqual(self.breaker.state, BreakerState.CLOSED)

    def test_half_open_after_cooldown_allows_single_probe(self):
        for _ in range(3):
            self.breaker.record_failure()
        self.clock.advance(9.9)
        self.assertFalse(self.breaker.allow_request())
        self.clock.advance(0.1)
        self.assertEqual(self.breaker.state, BreakerState.HALF_OPEN)
        self.assertTrue(self.breaker.allow_request())
        # Only one probe at a time.
        self.assertFalse(self.breaker.allow_request())

    def test_half_open_probe_success_closes(self):
        for _ in range(3):
            self.breaker.record_failure()
        self.clock.advance(10.0)
        self.assertTrue(self.breaker.allow_request())
        self.breaker.record_success()
        self.assertEqual(self.breaker.state, BreakerState.CLOSED)
        self.assertTrue(self.breaker.allow_request())

    def test_half_open_probe_failure_reopens_for_another_cooldown(self):
        for _ in range(3):
            self.breaker.record_failure()
        self.clock.advance(10.0)
        self.assertTrue(self.breaker.allow_request())
        self.breaker.record_failure()
        self.assertEqual(self.breaker.state, BreakerState.OPEN)
        self.assertFalse(self.breaker.allow_request())
        self.clock.advance(10.0)
        self.assertTrue(self.breaker.allow_request())


if __name__ == "__main__":
    unittest.main()
