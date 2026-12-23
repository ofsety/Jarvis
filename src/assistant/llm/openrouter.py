"""OpenRouter: backup LLM provider restricted to free models.

OpenRouter aggregates many vendors behind the chat/completions protocol.
Free models carry the ``:free`` suffix and are rate limited upstream (shared
pool), so 429/503 can happen with a valid key.

Paid-endpoint protection is two-fold:

1. At construction: the model id must be free (``:free`` or
   ``openrouter/free``) unless the policy explicitly allows paid models.
2. :func:`verify_free_in_catalog` checks the public catalogue (no key
   needed) and marks the model blocked when its price is not zero.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any

from assistant.config.providers import is_openrouter_free_id
from assistant.llm.base import Capabilities, PaidEndpointBlocked
from assistant.llm.http import get_json
from assistant.llm.keypool import KeyPool
from assistant.llm.openai_compat import OpenAICompatibleProvider

logger = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://openrouter.ai/api/v1"

_catalog_lock = threading.Lock()
_catalog: dict[str, dict[str, Any]] = {}
_catalog_time = 0.0
CATALOG_TTL = 3600.0


def fetch_catalog(base_url: str = DEFAULT_BASE_URL, *, force: bool = False) -> dict[str, dict[str, Any]]:
    """Public model list keyed by id (cached for an hour)."""
    global _catalog_time
    with _catalog_lock:
        if _catalog and not force and time.time() - _catalog_time < CATALOG_TTL:
            return dict(_catalog)
    data = get_json(f"{base_url.rstrip('/')}/models", timeout=30.0)
    models = {str(m.get("id")): m for m in data.get("data", []) if isinstance(m, dict)}
    with _catalog_lock:
        _catalog.clear()
        _catalog.update(models)
        _catalog_time = time.time()
    return models


def is_zero_priced(entry: dict[str, Any]) -> bool:
    pricing = entry.get("pricing") or {}
    for key in ("prompt", "completion", "request"):
        value = pricing.get(key, "0")
        try:
            if float(value or 0) != 0.0:
                return False
        except (TypeError, ValueError):
            return False
    return True


def free_tool_models(base_url: str = DEFAULT_BASE_URL) -> list[dict[str, Any]]:
    """Zero-priced models that accept the ``tools`` parameter."""
    out = []
    for model_id, entry in fetch_catalog(base_url).items():
        params = entry.get("supported_parameters") or []
        if is_zero_priced(entry) and "tools" in params:
            out.append({"id": model_id, "context_length": entry.get("context_length", 0)})
    return sorted(out, key=lambda m: m["id"])


class OpenRouterProvider(OpenAICompatibleProvider):
    def __init__(
        self,
        *,
        model: str,
        key_pool: KeyPool,
        base_url: str = DEFAULT_BASE_URL,
        capabilities: Capabilities | None = None,
        timeout: float = 90.0,
        referer: str = "",
        title: str = "",
        allow_paid: bool = False,
        max_output_tokens: int | None = None,
    ) -> None:
        if not allow_paid and not is_openrouter_free_id(model):
            raise PaidEndpointBlocked(
                f"OpenRouter model '{model}' is not a free model; "
                "only ':free' models are allowed by policy"
            )
        headers: dict[str, str] = {}
        if referer:
            headers["HTTP-Referer"] = referer
        if title:
            headers["X-Title"] = title
        super().__init__(
            provider_id="openrouter",
            model=model,
            base_url=base_url,
            key_pool=key_pool,
            capabilities=capabilities,
            timeout=timeout,
            extra_headers=headers,
            max_output_tokens=max_output_tokens,
            free=True,
        )
        self.allow_paid = allow_paid
        self.blocked_reason = ""

    def verify_free_in_catalog(self) -> tuple[bool, str]:
        """Check the public catalogue: listed and zero-priced."""
        try:
            catalog = fetch_catalog(self.base_url)
        except Exception as exc:
            return False, f"catalogue unavailable: {type(exc).__name__}"
        entry = catalog.get(self.model)
        if entry is None:
            self.model_missing = True
            return False, "model not in OpenRouter catalogue"
        if not self.allow_paid and not is_zero_priced(entry):
            self.blocked_reason = "model is not zero-priced"
            return False, self.blocked_reason
        return True, "free"

    def is_available(self) -> bool:
        return super().is_available() and not self.blocked_reason

    def generate(self, messages, tools=(), cancel=None):  # type: ignore[no-untyped-def]
        if self.blocked_reason:
            raise PaidEndpointBlocked(self.blocked_reason)
        return super().generate(messages, tools, cancel)

    def probe(self) -> tuple[bool, str]:
        ok, detail = self.verify_free_in_catalog()
        if not ok:
            return ok, detail
        if not self.pool.has_keys:
            return False, "no OPENROUTER_API_KEY_N in secrets.env"
        return super().probe()
