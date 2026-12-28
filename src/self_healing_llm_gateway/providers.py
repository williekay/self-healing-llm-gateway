"""Provider implementations: controllable mocks and a real HTTP provider."""

from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field


class ProviderError(Exception):
    """A provider call failed.

    ``retryable`` decides failover: timeouts, connection errors, 408, 429 and
    5xx are retryable (try the next provider). Other 4xx responses mean the
    request itself is bad, so failing over would just repeat the mistake;
    those are returned to the client immediately.
    """

    def __init__(self, message: str, *, status: int = 502, retryable: bool = True):
        super().__init__(message)
        self.status = status
        self.retryable = retryable


class ProviderTimeout(ProviderError):
    def __init__(self, message: str = "provider timed out"):
        super().__init__(message, status=504, retryable=True)


@dataclass
class ProviderResponse:
    content: str
    model: str
    usage: dict = field(default_factory=dict)


def _last_user_text(messages: list) -> str:
    for message in reversed(messages):
        if isinstance(message, dict) and message.get("role") == "user":
            content = message.get("content", "")
            if isinstance(content, str):
                return content
    return ""


def _estimate_usage(messages: list, content: str) -> dict:
    prompt = sum(
        len(str(m.get("content", "")).split()) for m in messages if isinstance(m, dict)
    )
    completion = len(content.split())
    return {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "total_tokens": prompt + completion,
    }


MOCK_MODES = ("healthy", "slow", "down", "bad_request")


class MockProvider:
    """Deterministic in-process provider the demo can kill and revive."""

    def __init__(
        self,
        name: str,
        *,
        model: str | None = None,
        latency_ms: float = 30.0,
        slow_delay_seconds: float = 1.5,
        mode: str = "healthy",
    ) -> None:
        self.name = name
        self.model = model or f"mock-{name}"
        self.latency_ms = latency_ms
        self.slow_delay_seconds = slow_delay_seconds
        self._lock = threading.Lock()
        self._mode = "healthy"
        self.set_mode(mode)
        self.calls = 0

    @property
    def mode(self) -> str:
        with self._lock:
            return self._mode

    def set_mode(self, mode: str) -> None:
        if mode not in MOCK_MODES:
            raise ValueError(f"mode must be one of {MOCK_MODES}, got {mode!r}")
        with self._lock:
            self._mode = mode

    def complete(self, request: dict, timeout_seconds: float) -> ProviderResponse:
        with self._lock:
            self.calls += 1
            mode = self._mode
        if mode == "down":
            raise ProviderError(f"{self.name} is down (mock)", status=503, retryable=True)
        if mode == "bad_request":
            raise ProviderError(
                f"{self.name} rejected the request (mock)", status=400, retryable=False
            )
        if mode == "slow":
            time.sleep(self.slow_delay_seconds)
        elif self.latency_ms:
            time.sleep(self.latency_ms / 1000.0)
        prompt = _last_user_text(request.get("messages", []))
        content = f"[{self.name}] Answer to: {prompt}" if prompt else f"[{self.name}] Hello."
        return ProviderResponse(
            content=content,
            model=self.model,
            usage=_estimate_usage(request.get("messages", []), content),
        )


class OpenAICompatibleProvider:
    """Talks to any OpenAI-compatible /chat/completions endpoint.

    Configured purely by environment: the base URL and model are passed in,
    and ``api_key_env`` is the *name* of the environment variable holding the
    key, so no secret ever lives in code or config files.
    """

    def __init__(
        self,
        name: str,
        *,
        base_url: str,
        model: str,
        api_key_env: str | None = None,
    ) -> None:
        self.name = name
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key_env = api_key_env

    def complete(self, request: dict, timeout_seconds: float) -> ProviderResponse:
        payload = {
            "model": self.model,
            "messages": request.get("messages", []),
        }
        for key in ("temperature", "max_tokens"):
            if key in request:
                payload[key] = request[key]
        headers = {"Content-Type": "application/json"}
        if self.api_key_env:
            api_key = os.environ.get(self.api_key_env)
            if not api_key:
                raise ProviderError(
                    f"environment variable {self.api_key_env} is not set",
                    status=500,
                    retryable=True,
                )
            headers["Authorization"] = f"Bearer {api_key}"
        http_request = urllib.request.Request(
            f"{self.base_url}/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(http_request, timeout=timeout_seconds) as resp:
                body = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            retryable = exc.code in (408, 429) or exc.code >= 500
            raise ProviderError(
                f"{self.name} returned HTTP {exc.code}",
                status=exc.code,
                retryable=retryable,
            ) from exc
        except (TimeoutError, urllib.error.URLError) as exc:
            reason = getattr(exc, "reason", exc)
            if isinstance(reason, TimeoutError) or "timed out" in str(reason).lower():
                raise ProviderTimeout(f"{self.name} timed out") from exc
            raise ProviderError(
                f"{self.name} unreachable: {reason}", status=502, retryable=True
            ) from exc
        try:
            content = body["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise ProviderError(
                f"{self.name} returned a malformed response", status=502, retryable=True
            ) from exc
        return ProviderResponse(
            content=content,
            model=body.get("model", self.model),
            usage=body.get("usage", {}),
        )
