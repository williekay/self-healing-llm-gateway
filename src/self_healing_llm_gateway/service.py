"""Service layer over the failover gateway.

Adds request validation, per-client rate limiting, an optional shared API
key (from the environment, never in code), a SQLite audit trail of every
request outcome, model listing and history/metrics views. The gateway core
(breakers, retries, failover) is untouched.
"""
from __future__ import annotations
import hashlib, hmac, logging, time
from .errors import ValidationError
from .gateway import Gateway, GatewayClientError, GatewayUnavailable
from .logging_setup import log_event
from .ratelimit import RateLimitError, TokenBucketLimiter
from .storage import HistoryRepository
from .validation import validate_chat_request

def paginate(items: list, *, limit: int = 20, offset: int = 0, max_limit: int = 100) -> dict:
    from .errors import ValidationError
    if limit < 1 or limit > max_limit:
        raise ValidationError(f"limit must be between 1 and {max_limit}")
    if offset < 0:
        raise ValidationError("offset must be >= 0")
    page = items[offset:offset + limit]
    return {"items": page, "total": len(items), "limit": limit, "offset": offset,
            "has_more": offset + len(page) < len(items)}

logger = logging.getLogger("self_healing_llm_gateway")

class UnauthorizedError(Exception):
    status = 401
    code = "unauthorized"

class GatewayService:
    def __init__(self, gateway: Gateway, repository: HistoryRepository | None = None,
                 limiter: TokenBucketLimiter | None = None, api_key: str | None = None):
        self.gateway = gateway
        self.repo = repository or HistoryRepository(":memory:")
        self.limiter = limiter or TokenBucketLimiter(120)
        self._api_key = api_key or None

    def check_auth(self, presented: str | None) -> None:
        if self._api_key is None:
            return
        if not presented or not hmac.compare_digest(presented, self._api_key):
            raise UnauthorizedError("missing or invalid API key")

    @staticmethod
    def _client_key(api_key: str | None, remote: str) -> str:
        if api_key:
            return "key:" + hashlib.sha256(api_key.encode()).hexdigest()[:16]
        return "ip:" + (remote or "unknown")

    def complete(self, body: dict, *, api_key=None, remote="") -> dict:
        self.check_auth(api_key)
        warnings = validate_chat_request(body)
        self.limiter.allow(self._client_key(api_key, remote))
        started = time.perf_counter()
        try:
            result = self.gateway.complete(body)
        except GatewayClientError as exc:
            self._audit(body, "client_error", provider=exc.provider,
                        detail=str(exc), latency_ms=(time.perf_counter() - started) * 1000)
            raise
        except GatewayUnavailable as exc:
            self._audit(body, "unavailable", detail="all providers unavailable",
                        latency_ms=(time.perf_counter() - started) * 1000)
            raise
        record = self._audit(body, "ok", provider=result.provider,
                             failover=result.failover, latency_ms=result.latency_ms)
        log_event(logger, "request_served", provider=result.provider,
                  failover=result.failover, latency_ms=result.latency_ms)
        return {"result": result, "warnings": warnings, "history_id": record["id"]}

    def _audit(self, body, status, *, provider=None, failover=False, detail=None, latency_ms=0.0):
        last_user = ""
        for message in reversed(body.get("messages") or []):
            if isinstance(message, dict) and message.get("role") == "user" \
                    and isinstance(message.get("content"), str):
                last_user = message["content"][:120]
                break
        return self.repo.record("request", {
            "model": body.get("model", "auto"), "provider": provider,
            "failover": failover, "detail": detail,
            "latency_ms": round(latency_ms, 2), "prompt_preview": last_user},
            status=status, label=last_user)

    def models(self) -> dict:
        data = []
        for slot in self.gateway.slots:
            model = getattr(slot.provider, "model", None) or slot.name
            data.append({"id": model, "object": "model", "owned_by": slot.name,
                         "breaker_state": slot.breaker.state.value})
        data.insert(0, {"id": "auto", "object": "model", "owned_by": "gateway",
                        "breaker_state": "n/a"})
        return {"object": "list", "data": data}

    def providers(self) -> dict:
        return {"providers": self.gateway.health()["providers"]}

    def history(self, *, status=None, query=None, limit=20, offset=0) -> dict:
        return self.repo.list(kind="request", status=status, query=query,
                              limit=limit, offset=offset)

    def health(self) -> dict:
        return self.gateway.health()

    def readiness(self) -> dict:
        health = self.gateway.health()
        return {"ready": health["status"] != "down", "status": health["status"]}

    def metrics(self) -> dict:
        snapshot = self.gateway.metrics.snapshot()
        snapshot["rate_limit"] = self.limiter.snapshot()
        snapshot["audit"] = self.repo.stats()
        return snapshot
