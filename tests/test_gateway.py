import time
import unittest

from self_healing_llm_gateway.gateway import (
    Gateway,
    GatewayClientError,
    GatewayUnavailable,
)
from self_healing_llm_gateway.providers import MockProvider

REQUEST = {"messages": [{"role": "user", "content": "hello"}]}


def make_gateway(primary, backup, **overrides):
    settings = dict(
        timeout_seconds=0.5,
        max_attempts_per_provider=2,
        retry_backoff_seconds=0.01,
        failure_threshold=2,
        cooldown_seconds=0.2,
    )
    settings.update(overrides)
    return Gateway([primary, backup], **settings)


class FailoverTests(unittest.TestCase):
    def test_healthy_primary_serves_without_failover(self):
        gateway = make_gateway(
            MockProvider("primary", latency_ms=1), MockProvider("backup", latency_ms=1)
        )
        result = gateway.complete(REQUEST)
        self.assertEqual(result.provider, "primary")
        self.assertFalse(result.failover)

    def test_failover_on_5xx(self):
        primary = MockProvider("primary", latency_ms=1, mode="down")
        backup = MockProvider("backup", latency_ms=1)
        gateway = make_gateway(primary, backup)
        result = gateway.complete(REQUEST)
        self.assertEqual(result.provider, "backup")
        self.assertTrue(result.failover)
        self.assertIn("[backup]", result.response.content)

    def test_failover_on_timeout(self):
        primary = MockProvider("primary", latency_ms=1, slow_delay_seconds=1.0, mode="slow")
        backup = MockProvider("backup", latency_ms=1)
        gateway = make_gateway(primary, backup, timeout_seconds=0.05)
        started = time.perf_counter()
        result = gateway.complete(REQUEST)
        elapsed = time.perf_counter() - started
        self.assertEqual(result.provider, "backup")
        self.assertTrue(result.failover)
        # Two timed-out attempts at 50 ms, nowhere near the 1 s slow delay.
        self.assertLess(elapsed, 0.9)

    def test_no_failover_on_4xx_client_error(self):
        primary = MockProvider("primary", latency_ms=1, mode="bad_request")
        backup = MockProvider("backup", latency_ms=1)
        gateway = make_gateway(primary, backup)
        with self.assertRaises(GatewayClientError) as ctx:
            gateway.complete(REQUEST)
        self.assertEqual(ctx.exception.status, 400)
        self.assertEqual(backup.calls, 0)
        # A bad request is not a sick provider: breaker stays closed.
        self.assertEqual(gateway.slots[0].breaker.state.value, "closed")

    def test_all_providers_down_raises_unavailable(self):
        gateway = make_gateway(
            MockProvider("primary", latency_ms=1, mode="down"),
            MockProvider("backup", latency_ms=1, mode="down"),
        )
        with self.assertRaises(GatewayUnavailable):
            gateway.complete(REQUEST)

    def test_open_breaker_skips_dead_primary(self):
        primary = MockProvider("primary", latency_ms=1, mode="down")
        backup = MockProvider("backup", latency_ms=1)
        gateway = make_gateway(primary, backup)
        gateway.complete(REQUEST)  # 2 failures -> breaker opens
        self.assertEqual(gateway.slots[0].breaker.state.value, "open")
        calls_after_open = primary.calls
        result = gateway.complete(REQUEST)
        self.assertEqual(result.provider, "backup")
        self.assertEqual(primary.calls, calls_after_open)  # skipped entirely
        self.assertEqual(result.attempts[0]["outcome"], "circuit_open")

    def test_half_open_recovery_returns_traffic_to_primary(self):
        primary = MockProvider("primary", latency_ms=1, mode="down")
        backup = MockProvider("backup", latency_ms=1)
        gateway = make_gateway(primary, backup, cooldown_seconds=0.15)
        self.assertEqual(gateway.complete(REQUEST).provider, "backup")
        primary.set_mode("healthy")
        # Still inside cooldown: backup keeps serving.
        self.assertEqual(gateway.complete(REQUEST).provider, "backup")
        time.sleep(0.2)
        result = gateway.complete(REQUEST)  # half-open probe
        self.assertEqual(result.provider, "primary")
        self.assertFalse(result.failover)
        self.assertEqual(gateway.slots[0].breaker.state.value, "closed")


class MetricsTests(unittest.TestCase):
    def test_metrics_accounting(self):
        primary = MockProvider("primary", latency_ms=1)
        backup = MockProvider("backup", latency_ms=1)
        gateway = make_gateway(primary, backup)
        gateway.complete(REQUEST)
        primary.set_mode("down")
        gateway.complete(REQUEST)
        gateway.complete(REQUEST)

        snap = gateway.metrics.snapshot()
        self.assertEqual(snap["requests_total"], 3)
        self.assertEqual(snap["requests_succeeded"], 3)
        self.assertEqual(snap["requests_failed"], 0)
        self.assertEqual(snap["success_rate"], 1.0)
        self.assertEqual(snap["failovers"], 2)
        self.assertEqual(snap["providers"]["primary"]["successes"], 1)
        self.assertEqual(snap["providers"]["primary"]["failures"], 2)
        self.assertEqual(snap["providers"]["backup"]["successes"], 2)
        self.assertEqual(snap["request_latency"]["count"], 3)
        self.assertIsNotNone(snap["request_latency"]["p95_ms"])


if __name__ == "__main__":
    unittest.main()
