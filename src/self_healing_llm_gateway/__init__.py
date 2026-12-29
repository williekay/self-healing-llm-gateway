"""Self-healing LLM gateway: automatic failover between AI providers."""

from .breaker import BreakerState, CircuitBreaker
from .gateway import Gateway, GatewayClientError, GatewayResult, GatewayUnavailable
from .metrics import Metrics
from .providers import MockProvider, OpenAICompatibleProvider, ProviderError

__version__ = "0.2.0"

__all__ = [
    "BreakerState",
    "CircuitBreaker",
    "Gateway",
    "GatewayClientError",
    "GatewayResult",
    "GatewayUnavailable",
    "Metrics",
    "MockProvider",
    "OpenAICompatibleProvider",
    "ProviderError",
    "__version__",
]
