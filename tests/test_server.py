import json
import os
import threading
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from self_healing_llm_gateway.gateway import Gateway
from self_healing_llm_gateway.providers import MockProvider, OpenAICompatibleProvider
from self_healing_llm_gateway.server import make_server


def http(base, method, path, body=None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        base + path, data=data, headers={"Content-Type": "application/json"}, method=method
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, dict(resp.headers), json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), json.loads(exc.read().decode("utf-8"))


class ServerTests(unittest.TestCase):
    def setUp(self):
        self.primary = MockProvider("primary", latency_ms=1)
        self.backup = MockProvider("backup", latency_ms=1)
        gateway = Gateway(
            [self.primary, self.backup],
            timeout_seconds=0.5,
            max_attempts_per_provider=2,
            retry_backoff_seconds=0.01,
            failure_threshold=2,
            cooldown_seconds=0.2,
        )
        self.server = make_server(gateway, "127.0.0.1", 0)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def chat(self):
        return http(
            self.base,
            "POST",
            "/v1/chat/completions",
            {"model": "auto", "messages": [{"role": "user", "content": "hi"}]},
        )

    def test_chat_completion_openai_shape_and_provider_header(self):
        status, headers, body = self.chat()
        self.assertEqual(status, 200)
        self.assertEqual(body["object"], "chat.completion")
        self.assertEqual(body["choices"][0]["message"]["role"], "assistant")
        self.assertEqual(body["gateway"]["provider"], "primary")
        self.assertFalse(body["gateway"]["failover"])
        self.assertEqual(headers.get("X-Gateway-Provider"), "primary")
        self.assertEqual(headers.get("X-Gateway-Failover"), "false")

    def test_kill_primary_via_control_endpoint_and_fail_over(self):
        status, _, _ = http(
            self.base, "POST", "/control/providers/primary", {"mode": "down"}
        )
        self.assertEqual(status, 200)
        status, headers, body = self.chat()
        self.assertEqual(status, 200)
        self.assertEqual(body["gateway"]["provider"], "backup")
        self.assertTrue(body["gateway"]["failover"])
        self.assertEqual(headers.get("X-Gateway-Failover"), "true")

    def test_health_endpoint_reports_breaker_state(self):
        status, _, body = http(self.base, "GET", "/health")
        self.assertEqual(status, 200)
        self.assertEqual(body["status"], "ok")
        self.assertEqual(body["providers"][0]["breaker"]["state"], "closed")
        http(self.base, "POST", "/control/providers/primary", {"mode": "down"})
        self.chat()
        status, _, body = http(self.base, "GET", "/health")
        self.assertEqual(status, 200)
        self.assertEqual(body["status"], "degraded")
        self.assertEqual(body["providers"][0]["breaker"]["state"], "open")

    def test_metrics_endpoint(self):
        self.chat()
        status, _, body = http(self.base, "GET", "/metrics")
        self.assertEqual(status, 200)
        self.assertEqual(body["requests_total"], 1)
        self.assertEqual(body["providers"]["primary"]["successes"], 1)

    def test_invalid_request_rejected(self):
        status, _, body = http(self.base, "POST", "/v1/chat/completions", {"messages": []})
        self.assertEqual(status, 400)
        self.assertIn("error", body)

    def test_unknown_route_404(self):
        status, _, _ = http(self.base, "GET", "/nope")
        self.assertEqual(status, 404)


class OpenAICompatibleProviderTests(unittest.TestCase):
    """The real provider, exercised against a local OpenAI-shaped stub."""

    def setUp(self):
        self.seen = {}

        seen = self.seen

        class Stub(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                seen["path"] = self.path
                seen["auth"] = self.headers.get("Authorization")
                seen["body"] = json.loads(self.rfile.read(length).decode("utf-8"))
                payload = json.dumps(
                    {
                        "model": "stub-model",
                        "choices": [
                            {"message": {"role": "assistant", "content": "stub answer"}}
                        ],
                        "usage": {"total_tokens": 7},
                    }
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        self.stub = ThreadingHTTPServer(("127.0.0.1", 0), Stub)
        self.thread = threading.Thread(target=self.stub.serve_forever, daemon=True)
        self.thread.start()
        self.base_url = f"http://127.0.0.1:{self.stub.server_address[1]}/v1"

    def tearDown(self):
        self.stub.shutdown()
        self.stub.server_close()
        self.thread.join(timeout=5)

    def test_calls_chat_completions_with_key_from_env(self):
        os.environ["TEST_PROVIDER_KEY"] = "test-key-not-a-secret"
        try:
            provider = OpenAICompatibleProvider(
                "real",
                base_url=self.base_url,
                model="stub-model",
                api_key_env="TEST_PROVIDER_KEY",
            )
            response = provider.complete(
                {"messages": [{"role": "user", "content": "hi"}]}, timeout_seconds=2.0
            )
        finally:
            del os.environ["TEST_PROVIDER_KEY"]
        self.assertEqual(response.content, "stub answer")
        self.assertEqual(self.seen["path"], "/v1/chat/completions")
        self.assertEqual(self.seen["auth"], "Bearer test-key-not-a-secret")
        self.assertEqual(self.seen["body"]["model"], "stub-model")


if __name__ == "__main__":
    unittest.main()
