"""Validation, rate limiting, auth, audit history and new endpoints.
Providers are the in-repo mocks (synthetic, no network, no keys)."""
import json, sys, threading, unittest, urllib.request, urllib.error
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from self_healing_llm_gateway.config import Settings, build_service
from self_healing_llm_gateway.errors import ValidationError
from self_healing_llm_gateway.gateway import Gateway
from self_healing_llm_gateway.providers import MockProvider
from self_healing_llm_gateway.ratelimit import RateLimitError, TokenBucketLimiter
from self_healing_llm_gateway.server import make_server
from self_healing_llm_gateway.service import GatewayService, UnauthorizedError
from self_healing_llm_gateway.storage import HistoryRepository
from self_healing_llm_gateway.validation import validate_chat_request

BODY = {"model": "auto", "messages": [{"role": "user", "content": "hello"}]}

def make_service(**kw):
    gateway = Gateway([MockProvider("primary", latency_ms=1),
                       MockProvider("backup", latency_ms=1)],
                      timeout_seconds=1.0, retry_backoff_seconds=0.001)
    return GatewayService(gateway, repository=HistoryRepository(":memory:"), **kw)

class ValidationTests(unittest.TestCase):
    def test_valid_body_no_warnings(self): self.assertEqual(validate_chat_request(BODY), [])
    def test_unknown_field_warns_not_rejects(self):
        self.assertEqual(validate_chat_request({**BODY, "trace_id": "x"}), ["unknown field: trace_id"])
    def test_bad_messages(self):
        for body in ({}, {"messages": []}, {"messages": [{"role": "root", "content": "x"}]},
                     {"messages": [{"role": "user", "content": "  "}]},
                     {"messages": [{"role": "user", "content": "x" * 20001}]},
                     {"messages": [{"role": "user", "content": "x"}] * 51}):
            with self.assertRaises(ValidationError): validate_chat_request(body)
    def test_bad_sampling_params(self):
        for extra in ({"temperature": 3}, {"temperature": True}, {"max_tokens": 0},
                      {"max_tokens": 99999}, {"top_p": 0}, {"stream": True}, {"model": ""}):
            with self.assertRaises(ValidationError): validate_chat_request({**BODY, **extra})
    def test_text_parts_content_ok(self):
        body = {"messages": [{"role": "user", "content": [{"type": "text", "text": "hi"}]}]}
        self.assertEqual(validate_chat_request(body), [])

class RateLimitTests(unittest.TestCase):
    def test_bucket_exhausts_and_refills(self):
        now = [1000.0]
        limiter = TokenBucketLimiter(60, clock=lambda: now[0])  # 1/sec
        for _ in range(60): limiter.allow("client-a")
        with self.assertRaises(RateLimitError) as ctx: limiter.allow("client-a")
        self.assertGreaterEqual(ctx.exception.retry_after_seconds, 1)
        limiter.allow("client-b")  # other clients unaffected
        now[0] += 2.0
        limiter.allow("client-a")  # refilled
        self.assertEqual(limiter.snapshot()["rejected"], 1)
    def test_invalid_rate(self):
        with self.assertRaises(ValidationError): TokenBucketLimiter(0)

class ServiceTests(unittest.TestCase):
    def test_complete_audits_history(self):
        svc = make_service()
        outcome = svc.complete(BODY, remote="127.0.0.1")
        self.assertEqual(outcome["result"].provider, "primary")
        history = svc.history()
        self.assertEqual(history["total"], 1)
        self.assertEqual(history["items"][0]["payload"]["provider"], "primary")
        self.assertEqual(svc.history(status="ok")["total"], 1)
        self.assertEqual(svc.history(status="unavailable")["total"], 0)
    def test_validation_happens_before_provider(self):
        svc = make_service()
        with self.assertRaises(ValidationError): svc.complete({"messages": []})
        self.assertEqual(svc.history()["total"], 0)
        self.assertEqual(svc.metrics()["requests_total"], 0)
    def test_rate_limit_enforced(self):
        svc = make_service(limiter=TokenBucketLimiter(1))
        svc.complete(BODY, remote="10.0.0.1")
        with self.assertRaises(RateLimitError): svc.complete(BODY, remote="10.0.0.1")
        svc.complete(BODY, remote="10.0.0.2")
    def test_api_key_auth(self):
        svc = make_service(api_key="test-key-not-a-secret")
        with self.assertRaises(UnauthorizedError): svc.complete(BODY)
        with self.assertRaises(UnauthorizedError): svc.complete(BODY, api_key="wrong")
        svc.complete(BODY, api_key="test-key-not-a-secret")
    def test_models_providers_readiness_metrics(self):
        svc = make_service()
        ids = [m["id"] for m in svc.models()["data"]]
        self.assertEqual(ids[0], "auto"); self.assertIn("mock-primary", ids)
        self.assertEqual(len(svc.providers()["providers"]), 2)
        self.assertTrue(svc.readiness()["ready"])
        svc.complete(BODY)
        metrics = svc.metrics()
        self.assertIn("rate_limit", metrics); self.assertEqual(metrics["audit"]["total"], 1)
    def test_failover_is_audited(self):
        svc = make_service()
        svc.gateway.provider_by_name("primary").set_mode("down")
        outcome = svc.complete(BODY)
        self.assertEqual(outcome["result"].provider, "backup")
        self.assertTrue(svc.history()["items"][0]["payload"]["failover"])
    def test_settings_from_env(self):
        import os
        old = dict(os.environ)
        os.environ.update({"GATEWAY_RATE_LIMIT_PER_MINUTE": "7", "GATEWAY_DB_PATH": ":memory:"})
        try:
            settings = Settings.from_env()
            self.assertEqual(settings.rate_limit_per_minute, 7)
            self.assertIsNotNone(build_service(settings))
        finally:
            os.environ.clear(); os.environ.update(old)

class EndpointTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.service = make_service()
        cls.server = make_server(cls.service.gateway, "127.0.0.1", 0, service=cls.service)
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
    @classmethod
    def tearDownClass(cls): cls.server.shutdown(); cls.server.server_close()
    def call(self, method, path, body=None, headers=None):
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", method=method,
            data=json.dumps(body).encode() if body is not None else None,
            headers={"Content-Type": "application/json", **(headers or {})})
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read()), resp.headers
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read()), e.headers
    def test_models_ready_providers(self):
        self.assertEqual(self.call("GET", "/v1/models")[1]["data"][0]["id"], "auto")
        self.assertTrue(self.call("GET", "/ready")[1]["ready"])
        self.assertEqual(len(self.call("GET", "/providers")[1]["providers"]), 2)
    def test_chat_then_history(self):
        status, body, _ = self.call("POST", "/v1/chat/completions", BODY)
        self.assertEqual(status, 200); self.assertIn("warnings", body)
        history = self.call("GET", "/history?status=ok&limit=5")[1]
        self.assertGreaterEqual(history["total"], 1)
    def test_invalid_chat_400_typed(self):
        status, body, _ = self.call("POST", "/v1/chat/completions",
                                    {"messages": [{"role": "user", "content": "x"}], "temperature": 9})
        self.assertEqual(status, 400); self.assertEqual(body["error"]["type"], "validation_error")
    def test_metrics_includes_audit_and_rate_limit(self):
        metrics = self.call("GET", "/metrics")[1]
        self.assertIn("audit", metrics); self.assertIn("rate_limit", metrics)

if __name__ == "__main__":
    unittest.main()
