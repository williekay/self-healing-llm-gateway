"""Live demo: kill the primary mid-flight, watch customers keep getting answers.

Starts the gateway with two mock providers on an ephemeral port, sends real
HTTP requests, kills the primary through the control endpoint, keeps sending,
then revives it and shows the circuit breaker probing and closing.
"""

from __future__ import annotations

import json
import threading
import time
import urllib.request

from .gateway import Gateway
from .metrics import latency_summary
from .providers import MockProvider
from .server import make_server


def _request(base: str, method: str, path: str, body: dict | None = None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        base + path,
        data=data,
        headers={"Content-Type": "application/json"},
        method=method,
    )
    started = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
            return resp.status, payload, (time.perf_counter() - started) * 1000
    except urllib.error.HTTPError as exc:
        payload = json.loads(exc.read().decode("utf-8"))
        return exc.code, payload, (time.perf_counter() - started) * 1000


def _chat(base: str, prompt: str):
    return _request(
        base,
        "POST",
        "/v1/chat/completions",
        {"model": "auto", "messages": [{"role": "user", "content": prompt}]},
    )


def _phase(base: str, label: str, count: int) -> list[dict]:
    print(f"\n{label}")
    rows = []
    for i in range(1, count + 1):
        status, payload, latency_ms = _chat(base, f"demo question {i}")
        gateway = payload.get("gateway", {})
        provider = gateway.get("provider", "-")
        failover = " (failover)" if gateway.get("failover") else ""
        print(
            f"  request {i}: HTTP {status}, served by {provider}{failover}, "
            f"{latency_ms:.0f} ms"
        )
        rows.append(
            {"status": status, "provider": provider, "latency_ms": latency_ms}
        )
    return rows


def _summarize(label: str, rows: list[dict]) -> str:
    summary = latency_summary([r["latency_ms"] for r in rows])
    ok = sum(1 for r in rows if r["status"] == 200)
    return (
        f"{label}: {ok}/{len(rows)} HTTP 200, "
        f"avg {summary['avg_ms']:.0f} ms, p95 {summary['p95_ms']:.0f} ms"
    )


def run_demo() -> dict:
    primary = MockProvider("primary", latency_ms=30)
    backup = MockProvider("backup", latency_ms=45)
    gateway = Gateway(
        [primary, backup],
        timeout_seconds=0.5,
        max_attempts_per_provider=2,
        retry_backoff_seconds=0.02,
        failure_threshold=2,
        cooldown_seconds=1.0,
    )
    server = make_server(gateway, "127.0.0.1", 0, control_enabled=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    print(f"Gateway up at {base} (primary + backup mocks, breaker cooldown 1s)")
    try:
        before = _phase(base, "Phase 1: primary healthy", 5)

        print("\n>>> Killing the primary (control endpoint: mode=down)")
        _request(base, "POST", "/control/providers/primary", {"mode": "down"})
        during = _phase(base, "Phase 2: primary down, customers keep asking", 5)
        _, health, _ = _request(base, "GET", "/health")
        primary_breaker = health["providers"][0]["breaker"]
        print(
            f"  health: {health['status']}, primary breaker "
            f"{primary_breaker['state']} after {primary_breaker['consecutive_failures']} "
            "consecutive failures"
        )

        print("\n>>> Reviving the primary (mode=healthy), waiting out the cooldown")
        _request(base, "POST", "/control/providers/primary", {"mode": "healthy"})
        time.sleep(1.1)
        after = _phase(base, "Phase 3: half-open probe, traffic returns to primary", 3)
        _, health, _ = _request(base, "GET", "/health")
        print(
            f"  health: {health['status']}, primary breaker "
            f"{health['providers'][0]['breaker']['state']}"
        )

        _, metrics, _ = _request(base, "GET", "/metrics")
        print("\nTimeline summary")
        print("  " + _summarize("Before (primary)", before))
        print("  " + _summarize("During (backup) ", during))
        print("  " + _summarize("After  (primary)", after))
        print(
            f"  Total: {metrics['requests_succeeded']}/{metrics['requests_total']} "
            f"succeeded ({metrics['success_rate'] * 100:.0f}%), "
            f"{metrics['failovers']} failovers, "
            f"primary failures {metrics['providers']['primary']['failures']}, "
            f"backup successes {metrics['providers']['backup']['successes']}"
        )
        return metrics
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


if __name__ == "__main__":
    run_demo()
