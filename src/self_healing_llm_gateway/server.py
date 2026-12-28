"""HTTP API on http.server: OpenAI-shaped chat completions, health, metrics."""

from __future__ import annotations

import json
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

from .config import Settings, build_gateway
from .gateway import Gateway, GatewayClientError, GatewayUnavailable, log_event
from .providers import MOCK_MODES, MockProvider


def make_handler(gateway: Gateway, control_enabled: bool = True):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "SelfHealingLLMGateway/0.1"

        def log_message(self, fmt, *args):  # keep stdout clean; we log JSON
            pass

        def _send_json(self, status: int, body: dict, headers: dict | None = None):
            payload = json.dumps(body).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            for key, value in (headers or {}).items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(payload)

        def _error(self, status: int, message: str, error_type: str = "gateway_error"):
            self._send_json(
                status,
                {"error": {"message": message, "type": error_type, "code": status}},
            )

        def _read_json(self) -> dict | None:
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b""
            if not raw:
                return {}
            try:
                parsed = json.loads(raw.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                return None
            return parsed if isinstance(parsed, dict) else None

        def do_GET(self):
            path = urlparse(self.path).path
            if path == "/health":
                health = gateway.health()
                self._send_json(200 if health["status"] != "down" else 503, health)
            elif path == "/metrics":
                self._send_json(200, gateway.metrics.snapshot())
            elif path == "/":
                self._send_json(
                    200,
                    {
                        "service": "self-healing-llm-gateway",
                        "endpoints": [
                            "POST /v1/chat/completions",
                            "GET /health",
                            "GET /metrics",
                            "POST /control/providers/{name}",
                        ],
                    },
                )
            else:
                self._error(404, f"no route for GET {path}", "not_found")

        def do_POST(self):
            path = urlparse(self.path).path
            if path == "/v1/chat/completions":
                self._chat_completions()
            elif path.startswith("/control/providers/"):
                self._control(path.rsplit("/", 1)[-1])
            else:
                self._error(404, f"no route for POST {path}", "not_found")

        def _chat_completions(self):
            body = self._read_json()
            if body is None:
                self._error(400, "request body must be a JSON object", "invalid_request")
                return
            messages = body.get("messages")
            if not isinstance(messages, list) or not messages:
                self._error(
                    400, "'messages' must be a non-empty list", "invalid_request"
                )
                return
            try:
                result = gateway.complete(body)
            except GatewayClientError as exc:
                self._error(exc.status, str(exc), "provider_client_error")
                return
            except GatewayUnavailable as exc:
                log_event("all_providers_unavailable", attempts=exc.attempts)
                self._send_json(
                    502,
                    {
                        "error": {
                            "message": "all providers unavailable",
                            "type": "gateway_unavailable",
                            "code": 502,
                        },
                        "gateway": {"attempts": exc.attempts},
                    },
                )
                return
            self._send_json(
                200,
                {
                    "id": f"chatcmpl-{uuid.uuid4().hex[:24]}",
                    "object": "chat.completion",
                    "created": int(time.time()),
                    "model": result.response.model,
                    "choices": [
                        {
                            "index": 0,
                            "message": {
                                "role": "assistant",
                                "content": result.response.content,
                            },
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": result.response.usage,
                    "gateway": {
                        "provider": result.provider,
                        "failover": result.failover,
                        "latency_ms": result.latency_ms,
                        "attempts": result.attempts,
                    },
                },
                headers={
                    "X-Gateway-Provider": result.provider,
                    "X-Gateway-Failover": "true" if result.failover else "false",
                },
            )

        def _control(self, name: str):
            if not control_enabled:
                self._error(403, "control endpoint is disabled", "forbidden")
                return
            provider = gateway.provider_by_name(name)
            if provider is None:
                self._error(404, f"unknown provider {name!r}", "not_found")
                return
            if not isinstance(provider, MockProvider):
                self._error(
                    400, f"provider {name!r} is not a mock and cannot be controlled",
                    "invalid_request",
                )
                return
            body = self._read_json()
            if body is None or body.get("mode") not in MOCK_MODES:
                self._error(
                    400, f"'mode' must be one of {list(MOCK_MODES)}", "invalid_request"
                )
                return
            provider.set_mode(body["mode"])
            log_event("mock_provider_mode_changed", provider=name, mode=body["mode"])
            self._send_json(200, {"provider": name, "mode": provider.mode})

    return Handler


def make_server(
    gateway: Gateway, host: str = "127.0.0.1", port: int = 0, control_enabled: bool = True
) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer((host, port), make_handler(gateway, control_enabled))
    server.daemon_threads = True
    return server


def serve(settings: Settings | None = None) -> None:
    settings = settings or Settings.from_env()
    gateway = build_gateway(settings)
    server = make_server(
        gateway, settings.host, settings.port, settings.control_enabled
    )
    log_event(
        "gateway_listening",
        host=settings.host,
        port=settings.port,
        providers=[slot.name for slot in gateway.slots],
    )
    print(f"self-healing-llm-gateway listening on http://{settings.host}:{settings.port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
        server.server_close()
