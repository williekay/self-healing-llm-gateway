import json, sys, threading, unittest, urllib.request, urllib.error
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from self_healing_llm_gateway.gateway import Gateway
from self_healing_llm_gateway.providers import MockProvider
from self_healing_llm_gateway.ratelimit import TokenBucketLimiter
from self_healing_llm_gateway.server import make_server
from self_healing_llm_gateway.service import GatewayService
from self_healing_llm_gateway.storage import HistoryRepository
BODY = {"model": "auto", "messages": [{"role": "user", "content": "hello"}]}
def make_service(**kw):
    gw = Gateway([MockProvider("primary", latency_ms=1), MockProvider("backup", latency_ms=1)],
                 timeout_seconds=1.0, retry_backoff_seconds=0.001)
    return GatewayService(gw, repository=HistoryRepository(":memory:"), **kw)
class ExtraServiceTests(unittest.TestCase):
    def test_history_query_filter(self):
        svc = make_service(); svc.complete(BODY); svc.complete(
            {"messages": [{"role": "user", "content": "goodbye"}]})
        self.assertEqual(svc.history(query="goodbye")["total"], 1)
    def test_history_pagination(self):
        svc = make_service()
        for _ in range(3): svc.complete(BODY)
        page = svc.history(limit=2)
        self.assertEqual(len(page["items"]), 2); self.assertTrue(page["has_more"])
    def test_warnings_surface(self):
        svc = make_service()
        outcome = svc.complete({**BODY, "trace_id": "abc"})
        self.assertEqual(outcome["warnings"], ["unknown field: trace_id"])
class ExtraEndpointTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.service = make_service(api_key="test-key", limiter=TokenBucketLimiter(2))
        cls.server = make_server(cls.service.gateway, "127.0.0.1", 0, service=cls.service)
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
    @classmethod
    def tearDownClass(cls): cls.server.shutdown(); cls.server.server_close()
    def call(self, body, headers=None):
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}/v1/chat/completions",
            method="POST", data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json", **(headers or {})})
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read()), resp.headers
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read()), e.headers
    def test_unauthorized_without_key(self):
        status, body, _ = self.call(BODY)
        self.assertEqual(status, 401); self.assertEqual(body["error"]["type"], "unauthorized")
    def test_rate_limited_with_retry_after(self):
        headers = {"Authorization": "Bearer test-key"}
        self.assertEqual(self.call(BODY, headers)[0], 200)
        self.assertEqual(self.call(BODY, headers)[0], 200)
        status, body, resp_headers = self.call(BODY, headers)
        self.assertEqual(status, 429)
        self.assertIsNotNone(resp_headers.get("Retry-After"))
if __name__ == "__main__": unittest.main()
