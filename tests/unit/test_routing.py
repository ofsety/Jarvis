"""Unit tests for hybrid routing."""
from __future__ import annotations


from assistant.llm.base import Capabilities, LLMProvider, Message
from assistant.llm.routing import (
    BudgetConfig,
    BudgetManager,
    HybridRouter,
    PrivacyLevel,
    PrivacyRouter,
    UsageRecord,
    create_hybrid_router,
)
from assistant.llm.router import RouterConfig


class FakeProvider(LLMProvider):
    def __init__(self, name: str, *, available: bool = True, tools: bool = True):
        self._name = name
        self._available = available
        self.capabilities = Capabilities(supports_tools=tools)

    @property
    def name(self) -> str:
        return self._name

    def generate(self, messages, tools=(), cancel=None):
        from assistant.llm.base import LLMResponse
        return LLMResponse(message=Message(role="assistant", content="test"))

    def is_available(self) -> bool:
        return self._available


class TestPrivacyRouter:
    def test_public_content(self) -> None:
        router = PrivacyRouter()
        messages = [Message(role="user", content="What is the weather?")]
        assert router.analyze(messages) == PrivacyLevel.PUBLIC

    def test_sensitive_password(self) -> None:
        router = PrivacyRouter()
        messages = [Message(role="user", content="My password is secret123")]
        assert router.analyze(messages) == PrivacyLevel.SENSITIVE

    def test_sensitive_api_key(self) -> None:
        router = PrivacyRouter()
        messages = [Message(role="user", content="api_key=sk-12345")]
        assert router.analyze(messages) == PrivacyLevel.SENSITIVE

    def test_internal_private(self) -> None:
        router = PrivacyRouter()
        messages = [Message(role="user", content="This is private information")]
        assert router.analyze(messages) == PrivacyLevel.INTERNAL

    def test_should_use_local_sensitive(self) -> None:
        router = PrivacyRouter()
        messages = [Message(role="user", content="password: test")]
        assert router.should_use_local(messages) is True

    def test_should_use_local_public(self) -> None:
        router = PrivacyRouter()
        messages = [Message(role="user", content="Hello world")]
        assert router.should_use_local(messages) is False


class TestBudgetManager:
    def test_record_usage(self) -> None:
        manager = BudgetManager(BudgetConfig())
        record = UsageRecord("test", 100, 50, 0.01)
        manager.record_usage(record)
        assert manager.get_daily_usage() == 0.01

    def test_check_budget_within_limit(self) -> None:
        manager = BudgetManager(BudgetConfig(daily_limit_usd=10.0))
        ok, _ = manager.check_budget(0.01)
        assert ok is True

    def test_check_budget_exceeds_limit(self) -> None:
        manager = BudgetManager(BudgetConfig(per_request_limit_usd=0.001))
        ok, msg = manager.check_budget(0.01)
        assert ok is False

    def test_get_stats(self) -> None:
        manager = BudgetManager(BudgetConfig())
        manager.record_usage(UsageRecord("test", 100, 50, 0.01))
        stats = manager.get_stats()
        assert stats["total_requests"] == 1


class TestHybridRouter:
    def test_privacy_routes_to_local(self) -> None:
        local = FakeProvider("ollama:llama3")
        cloud = FakeProvider("openai:gpt-4")
        router = HybridRouter()
        router.register_provider(local)
        router.register_provider(cloud)

        messages = [Message(role="user", content="my password is secret")]
        selected = router.select_provider(messages)
        assert selected.name == "ollama:llama3"

    def test_public_uses_primary(self) -> None:
        local = FakeProvider("ollama:llama3")
        cloud = FakeProvider("openai:gpt-4")
        config = RouterConfig(primary_provider="openai:gpt-4")
        router = HybridRouter(config=config)
        router.register_provider(local)
        router.register_provider(cloud)

        messages = [Message(role="user", content="What is Python?")]
        selected = router.select_provider(messages)
        assert selected.name == "openai:gpt-4"

    def test_record_usage(self) -> None:
        router = HybridRouter()
        router.register_provider(FakeProvider("test:model"))
        router.record_usage("test:model", 100, 50, 0.01)
        stats = router.get_provider_stats()
        assert "test:model" in stats
        assert stats["test:model"]["requests"] == 1


class TestCreateHybridRouter:
    def test_factory(self) -> None:
        providers = [FakeProvider("ollama:llama3"), FakeProvider("openai:gpt-4")]
        router = create_hybrid_router(providers, primary="ollama:llama3")
        assert len(router._providers) == 2