"""Environment-only configuration. No secrets in code, ever."""

from __future__ import annotations

import os
from dataclasses import dataclass

from .gateway import Gateway
from .providers import MockProvider, OpenAICompatibleProvider


@dataclass
class Settings:
    host: str = "127.0.0.1"
    port: int = 8080
    timeout_seconds: float = 2.0
    max_attempts_per_provider: int = 2
    retry_backoff_seconds: float = 0.05
    failure_threshold: int = 3
    cooldown_seconds: float = 5.0
    control_enabled: bool = True
    db_path: str = "data/gateway-history.db"
    rate_limit_per_minute: int = 120
    api_key: str | None = None

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            host=os.environ.get("GATEWAY_HOST", "127.0.0.1"),
            port=int(os.environ.get("GATEWAY_PORT", "8080")),
            timeout_seconds=float(os.environ.get("PROVIDER_TIMEOUT_SECONDS", "2.0")),
            max_attempts_per_provider=int(os.environ.get("PROVIDER_MAX_ATTEMPTS", "2")),
            retry_backoff_seconds=float(os.environ.get("RETRY_BACKOFF_SECONDS", "0.05")),
            failure_threshold=int(os.environ.get("CIRCUIT_FAILURE_THRESHOLD", "3")),
            cooldown_seconds=float(os.environ.get("CIRCUIT_COOLDOWN_SECONDS", "5.0")),
            control_enabled=os.environ.get("GATEWAY_CONTROL_ENABLED", "true").lower()
            in ("1", "true", "yes"),
            db_path=os.environ.get("GATEWAY_DB_PATH", "data/gateway-history.db"),
            rate_limit_per_minute=int(os.environ.get("GATEWAY_RATE_LIMIT_PER_MINUTE", "120")),
            api_key=os.environ.get("GATEWAY_API_KEY") or None,
        )


def _build_provider(prefix: str, default_name: str, default_latency_ms: float):
    """Build one provider from <PREFIX>_TYPE etc.

    TYPE=mock (default): controllable mock.
    TYPE=openai: real OpenAI-compatible endpoint. <PREFIX>_BASE_URL and
    <PREFIX>_MODEL are required; <PREFIX>_API_KEY_ENV names the environment
    variable that holds the key.
    """
    provider_type = os.environ.get(f"{prefix}_TYPE", "mock").lower()
    name = os.environ.get(f"{prefix}_NAME", default_name)
    if provider_type == "mock":
        return MockProvider(
            name,
            model=os.environ.get(f"{prefix}_MODEL") or None,
            latency_ms=float(
                os.environ.get(f"{prefix}_MOCK_LATENCY_MS", str(default_latency_ms))
            ),
            mode=os.environ.get(f"{prefix}_MOCK_MODE", "healthy"),
        )
    if provider_type == "openai":
        base_url = os.environ.get(f"{prefix}_BASE_URL")
        model = os.environ.get(f"{prefix}_MODEL")
        if not base_url or not model:
            raise ValueError(
                f"{prefix}_BASE_URL and {prefix}_MODEL are required when "
                f"{prefix}_TYPE=openai"
            )
        return OpenAICompatibleProvider(
            name,
            base_url=base_url,
            model=model,
            api_key_env=os.environ.get(f"{prefix}_API_KEY_ENV") or None,
        )
    raise ValueError(f"{prefix}_TYPE must be 'mock' or 'openai', got {provider_type!r}")


def build_gateway(settings: Settings | None = None) -> Gateway:
    settings = settings or Settings.from_env()
    providers = [
        _build_provider("PRIMARY", "primary", 30.0),
        _build_provider("BACKUP", "backup", 45.0),
    ]
    return Gateway(
        providers,
        timeout_seconds=settings.timeout_seconds,
        max_attempts_per_provider=settings.max_attempts_per_provider,
        retry_backoff_seconds=settings.retry_backoff_seconds,
        failure_threshold=settings.failure_threshold,
        cooldown_seconds=settings.cooldown_seconds,
    )


def build_service(settings: Settings | None = None):
    """Gateway + service layer (validation, rate limit, audit) from settings."""
    from .ratelimit import TokenBucketLimiter
    from .service import GatewayService
    from .storage import HistoryRepository
    settings = settings or Settings.from_env()
    return GatewayService(
        build_gateway(settings),
        repository=HistoryRepository(settings.db_path),
        limiter=TokenBucketLimiter(settings.rate_limit_per_minute),
        api_key=settings.api_key,
    )
