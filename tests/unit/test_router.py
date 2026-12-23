"""Unit tests for the LLM Router."""
from __future__ import annotations


import pytest

from assistant.llm.base import Capabilities, LLMProvider, Message
from assistant.llm.router import (
    DefaultRouter,
    RouterConfig,
    create_router_from_settings,
)


class FakeProvider(LLMProvider):
    """Fake provider for testing."""

    def __init__(self, name: str, *, available: bool = True, tools: bool = True):
        self._name = name
        self._available = available
        self._tools = tools

    @property
    def name(self) -> str:
        return self._name

    @property
    def capabilities(self) -> Capabilities:
        return Capabilities(supports_tools=self._tools)

    def generate(self, messages, tools=(), cancel=None):
        raise NotImplementedError

    def is_available(self) -> bool:
        return self._available


class TestRouterConfig:
    """Tests for RouterConfig."""

    def test_defaults(self) -> None:
        config = RouterConfig()
        assert config.primary_provider == ""
        assert config.fallback_providers == []
        assert config.local_preference is True


class TestDefaultRouter:
    """Tests for the DefaultRouter class."""

    def test_register_provider(self) -> None:
        router = DefaultRouter()
        provider = FakeProvider("test-provider")
        router.register_provider(provider)
        assert "test-provider" in router._providers

    def test_select_primary_provider(self) -> None:
        """Test that primary provider is selected when available."""
        router = DefaultRouter(RouterConfig(primary_provider="primary"))
        primary = FakeProvider("primary")
        secondary = FakeProvider("secondary")
        router.register_provider(primary)
        router.register_provider(secondary)

        selected = router.select_provider([Message(role="user", content="Hi")])
        assert selected.name == "primary"

    def test_fallback_when_primary_unavailable(self) -> None:
        """Test fallback when primary is unavailable."""
        router = DefaultRouter(
            RouterConfig(primary_provider="unavailable", fallback_providers=["fallback"])
        )
        router.register_provider(FakeProvider("unavailable", available=False))
        fallback = FakeProvider("fallback")
        router.register_provider(fallback)

        selected = router.select_provider([Message(role="user", content="Hi")])
        assert selected.name == "fallback"

    def test_first_available_when_no_config(self) -> None:
        """Test that first available provider is selected when no config."""
        router = DefaultRouter()
        router.register_provider(FakeProvider("first", available=False))
        second = FakeProvider("second", available=True)
        router.register_provider(second)

        selected = router.select_provider([Message(role="user", content="Hi")])
        assert selected.name == "second"

    def test_requires_tools_filters_providers(self) -> None:
        """Test that tools requirement filters providers."""
        router = DefaultRouter()
        router.register_provider(FakeProvider("no-tools", tools=False))
        with_tools = FakeProvider("with-tools", tools=True)
        router.register_provider(with_tools)

        selected = router.select_provider(
            [Message(role="user", content="Hi")], requires_tools=True
        )
        assert selected.name == "with-tools"

    def test_no_providers_raises_error(self) -> None:
        """Test that selecting from empty router raises."""
        router = DefaultRouter()
        with pytest.raises(RuntimeError, match="No LLM providers"):
            router.select_provider([Message(role="user", content="Hi")])

    def test_all_unavailable_returns_first(self) -> None:
        """Test that when all unavailable, first provider is returned."""
        router = DefaultRouter()
        first = FakeProvider("first", available=False)
        router.register_provider(first)
        router.register_provider(FakeProvider("second", available=False))

        selected = router.select_provider([Message(role="user", content="Hi")])
        assert selected.name == "first"

    def test_available_providers_list(self) -> None:
        """Test available_providers property."""
        router = DefaultRouter()
        router.register_provider(FakeProvider("p1", available=True))
        router.register_provider(FakeProvider("p2", available=False))
        router.register_provider(FakeProvider("p3", available=True))

        available = router.available_providers
        assert "p1" in available
        assert "p2" not in available
        assert "p3" in available


class TestCreateRouterFromSettings:
    """Tests for the create_router_from_settings factory."""

    def test_empty_settings(self) -> None:
        providers = [FakeProvider("test")]
        router = create_router_from_settings({}, providers)
        assert "test" in router._providers

    def test_with_primary(self) -> None:
        providers = [FakeProvider("p1"), FakeProvider("p2")]
        router = create_router_from_settings({"primary_provider": "p2"}, providers)
        selected = router.select_provider([Message(role="user", content="Hi")])
        assert selected.name == "p2"

    def test_with_fallbacks(self) -> None:
        providers = [FakeProvider("p1", available=False), FakeProvider("p2"), FakeProvider("p3")]
        router = create_router_from_settings(
            {"primary_provider": "p1", "fallback_providers": ["p3", "p2"]}, providers
        )
        selected = router.select_provider([Message(role="user", content="Hi")])
        assert selected.name == "p3"