"""LLM subsystem: provider abstraction, transport, key pools and routing.

Cloud providers: NVIDIA, Groq, OpenRouter (free models only), all through
the shared chat/completions adapter. Local: Ollama.
"""

from assistant.llm.base import (
    AuthError,
    BadResponse,
    Capabilities,
    CancellationToken,
    ContextTooLong,
    LLMProvider,
    LLMResponse,
    Message,
    ModelNotFound,
    NoKeysAvailable,
    OperationCancelled,
    PaidEndpointBlocked,
    ProviderError,
    ProviderUnavailable,
    QuotaExhausted,
    RateLimited,
    ToolCall,
    ToolSpec,
    Usage,
    error_for_status,
)
from assistant.llm.http import DEFAULT_TIMEOUT, get_json, post_json, post_json_lines
from assistant.llm.keypool import KeyPool, KeyStatus
from assistant.llm.ollama import DEFAULT_BASE_URL as OLLAMA_DEFAULT_BASE_URL, OllamaProvider
from assistant.llm.openai_compat import OpenAICompatibleProvider
from assistant.llm.openrouter import (
    DEFAULT_BASE_URL as OPENROUTER_DEFAULT_BASE_URL,
    OpenRouterProvider,
)
from assistant.llm.router import (
    DefaultRouter,
    LLMRouter,
    RouterConfig,
    create_router_from_settings,
)
from assistant.llm.routing import (
    BudgetConfig,
    BudgetManager,
    HybridRouter,
    PrivacyLevel,
    PrivacyRouter,
    RoutingConfig,
    UsageRecord,
    create_hybrid_router,
)

__all__ = [
    "AuthError",
    "BadResponse",
    "Capabilities",
    "CancellationToken",
    "ContextTooLong",
    "LLMProvider",
    "LLMResponse",
    "Message",
    "ModelNotFound",
    "NoKeysAvailable",
    "OperationCancelled",
    "PaidEndpointBlocked",
    "ProviderError",
    "ProviderUnavailable",
    "QuotaExhausted",
    "RateLimited",
    "ToolCall",
    "ToolSpec",
    "Usage",
    "error_for_status",
    "DEFAULT_TIMEOUT",
    "get_json",
    "post_json",
    "post_json_lines",
    "KeyPool",
    "KeyStatus",
    "OllamaProvider",
    "OLLAMA_DEFAULT_BASE_URL",
    "OpenAICompatibleProvider",
    "OpenRouterProvider",
    "OPENROUTER_DEFAULT_BASE_URL",
    "DefaultRouter",
    "LLMRouter",
    "RouterConfig",
    "create_router_from_settings",
    "HybridRouter",
    "PrivacyRouter",
    "PrivacyLevel",
    "BudgetManager",
    "BudgetConfig",
    "RoutingConfig",
    "UsageRecord",
    "create_hybrid_router",
]
