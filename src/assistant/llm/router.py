"""LLM Router: selects which provider to use for each request.

The router decides which LLM provider handles a given request based
on configuration, provider availability, and optional custom rules.
This enables the hybrid local/cloud architecture described in the spec.
"""
from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Sequence

from assistant.llm.base import (
    LLMProvider,
    Message,
)

logger = logging.getLogger(__name__)


class LLMRouter(ABC):
    """Abstract base for LLM routing strategies."""

    @abstractmethod
    def select_provider(
        self,
        messages: Sequence[Message],
        *,
        requires_tools: bool = False,
    ) -> LLMProvider:
        """Select the best provider for this request."""
        ...

    def provider_chain(
        self,
        messages: Sequence[Message],
        *,
        requires_tools: bool = False,
    ) -> list[LLMProvider]:
        """Ordered providers to try, most preferred first.

        The default implementation returns only the selected provider, so a
        router that does not implement failover keeps working. Runtimes that
        fail at generation time (a rate limit, an exhausted account) can only
        be recovered by trying the next provider, which needs the whole chain.
        """
        return [self.select_provider(messages, requires_tools=requires_tools)]

    @abstractmethod
    def register_provider(self, provider: LLMProvider) -> None:
        """Register a new provider for potential routing."""
        ...


@dataclass
class RouterConfig:
    """Configuration for the default router."""
    primary_provider: str = ""
    fallback_providers: list[str] = field(default_factory=list)
    local_preference: bool = True


class DefaultRouter(LLMRouter):
    """Simple config-based router with fallback chain.

    Selects providers in priority order:
    1. Primary provider (if available)
    2. Fallback providers in order
    3. First available provider as last resort
    """

    def __init__(self, config: RouterConfig | None = None) -> None:
        self._config = config or RouterConfig()
        self._providers: dict[str, LLMProvider] = {}

    def register_provider(self, provider: LLMProvider) -> None:
        """Register a provider by its name."""
        self._providers[provider.name] = provider
        logger.info("Registered LLM provider: %s", provider.name)

    def replace_providers(self, providers: Sequence[LLMProvider]) -> None:
        """The set of models changed while running (keys were added or removed)."""
        self._providers = {p.name: p for p in providers}

    def select_provider(
        self,
        messages: Sequence[Message],
        *,
        requires_tools: bool = False,
    ) -> LLMProvider:
        """Select provider based on config priority and availability."""
        if not self._providers:
            raise RuntimeError("No LLM providers registered")

        # Build priority list
        priority: list[str] = []
        if self._config.primary_provider:
            priority.append(self._config.primary_provider)
        priority.extend(self._config.fallback_providers)

        # Try priority order first
        for name in priority:
            provider = self._providers.get(name)
            if provider and self._is_suitable(provider, requires_tools):
                return provider

        # Fallback: first available suitable provider
        for provider in self._providers.values():
            if self._is_suitable(provider, requires_tools):
                return provider

        # Last resort: return first provider even if not ideal
        return next(iter(self._providers.values()))

    def _is_suitable(self, provider: LLMProvider, requires_tools: bool) -> bool:
        """Check if provider meets requirements."""
        if requires_tools and not provider.capabilities.supports_tools:
            return False
        return provider.is_available()

    def provider_chain(
        self,
        messages: Sequence[Message],
        *,
        requires_tools: bool = False,
    ) -> list[LLMProvider]:
        """Return every suitable provider, most preferred first.

        ``select_provider`` only answers "who is best right now", which is not
        enough when that provider turns out to be rate limited or out of credit
        at generation time. The chain lets the agent try the next one.
        """
        if not self._providers:
            raise RuntimeError("No LLM providers registered")

        ordered: list[LLMProvider] = []
        seen: set[str] = set()

        priority: list[str] = []
        if self._config.primary_provider:
            priority.append(self._config.primary_provider)
        priority.extend(self._config.fallback_providers)

        for name in priority:
            provider = self._providers.get(name)
            if provider and name not in seen and self._is_suitable(provider, requires_tools):
                seen.add(name)
                ordered.append(provider)

        # Anything registered but not named in the config, in registration order.
        for provider in self._providers.values():
            if provider.name not in seen and self._is_suitable(provider, requires_tools):
                seen.add(provider.name)
                ordered.append(provider)

        return ordered

    @property
    def available_providers(self) -> list[str]:
        """List names of currently available providers."""
        return [name for name, p in self._providers.items() if p.is_available()]


def create_router_from_settings(
    settings: dict[str, Any],
    providers: Sequence[LLMProvider],
) -> DefaultRouter:
    """Factory: create a router from config dict and provider instances.

    Expected settings keys:
    - primary_provider: name of preferred provider
    - fallback_providers: list of fallback provider names
    - local_preference: whether to prefer local providers
    """
    config = RouterConfig(
        primary_provider=settings.get("primary_provider", ""),
        fallback_providers=list(settings.get("fallback_providers", [])),
        local_preference=bool(settings.get("local_preference", True)),
    )
    router = DefaultRouter(config)
    for provider in providers:
        router.register_provider(provider)
    return router