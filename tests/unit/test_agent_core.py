"""Unit tests for the Agent Core."""
from __future__ import annotations


import pytest

import assistant.tools.base
from assistant.agent.core import AgentConfig, AgentResult
from assistant.llm.base import (
    Capabilities,
    LLMProvider,
    LLMResponse,
    Message,
    ToolCall,
)
from assistant.llm.router import LLMRouter
from assistant.tools.base import ToolResult
from assistant.tools.registry import ToolRegistry


class FakeProvider(LLMProvider):
    """Fake LLM provider for testing."""

    def __init__(self, responses: list[LLMResponse] | None = None, name: str = "fake:provider"):
        self._responses = responses or []
        self._call_count = 0
        self.name = name
        self.capabilities = Capabilities(supports_tools=True)

    def generate(self, messages, tools=(), cancel=None):
        if self._call_count < len(self._responses):
            response = self._responses[self._call_count]
            self._call_count += 1
            return response
        return LLMResponse(
            message=Message(role="assistant", content="Default response"),
            model=self.name,
        )

    def is_available(self) -> bool:
        return True


class FakeRouter(LLMRouter):
    """Fake router that returns a fixed provider."""

    def __init__(self, provider: LLMProvider):
        self._provider = provider

    def select_provider(self, messages, *, requires_tools=False) -> LLMProvider:
        return self._provider

    def register_provider(self, provider: LLMProvider) -> None:
        pass


class SimpleTool(assistant.tools.base.Tool):
    """Simple tool for testing."""

    name = "simple_tool"
    description = "Returns a fixed result"
    parameters = {
        "type": "object",
        "properties": {"input": {"type": "string"}},
        "required": [],
    }

    def execute(self, **kwargs) -> ToolResult:
        return ToolResult.success(data="tool_output", tool_name=self.name)


@pytest.fixture
def registry() -> ToolRegistry:
    reg = ToolRegistry()
    reg.register(SimpleTool())
    return reg


@pytest.fixture
def text_response() -> LLMResponse:
    return LLMResponse(
        message=Message(role="assistant", content="Hello! How can I help?"),
        model="fake",
    )


@pytest.fixture
def tool_call_response() -> LLMResponse:
    return LLMResponse(
        message=Message(
            role="assistant",
            content="",
            tool_calls=(ToolCall(id="call_1", name="simple_tool", arguments_json='{"input": "test"}'),),
        ),
        model="fake",
        finish_reason="tool_calls",
    )


class TestAgentConfig:
    def test_defaults(self) -> None:
        config = AgentConfig()
        assert config.max_tool_rounds == 5
        assert "helpful" in config.system_prompt.lower()

    def test_custom(self) -> None:
        config = AgentConfig(max_tool_rounds=10, system_prompt="Custom")
        assert config.max_tool_rounds == 10
        assert config.system_prompt == "Custom"


class TestAgentResult:
    def test_success_result(self) -> None:
        result = AgentResult(response="Hello!", success=True)
        assert result.response == "Hello!"
        assert result.had_tool_calls is False

    def test_result_with_tool_calls(self) -> None:
        result = AgentResult(response="Done", tool_calls=[{"name": "tool1"}])
        assert result.had_tool_calls is True

    def test_failure_result(self) -> None:
        result = AgentResult(response="Error", success=False, error="Failed")
        assert result.success is False
        assert result.error == "Failed"


class TestAgentCore:
    """Tests for AgentCore."""

    def test_init(self, registry: ToolRegistry) -> None:
        provider = FakeProvider()
        router = FakeRouter(provider)
        from assistant.agent.core import AgentCore
        agent = AgentCore(router=router, registry=registry)
        assert agent.conversation.message_count == 0

    def test_process_simple_message(self, registry: ToolRegistry, text_response: LLMResponse) -> None:
        """Test processing a message that gets a direct response."""
        from assistant.agent.core import AgentCore
        provider = FakeProvider(responses=[text_response])
        router = FakeRouter(provider)
        agent = AgentCore(router=router, registry=registry)

        result = agent.process_message("Hello")

        assert result.success is True
        assert result.response == "Hello! How can I help?"
        assert result.had_tool_calls is False
        assert result.model_used == "fake:provider"

    def test_process_with_tool_call(
        self, registry: ToolRegistry, tool_call_response: LLMResponse, text_response: LLMResponse
    ) -> None:
        """Test processing a message that triggers a tool call."""
        from assistant.agent.core import AgentCore
        provider = FakeProvider(responses=[tool_call_response, text_response])
        router = FakeRouter(provider)
        agent = AgentCore(router=router, registry=registry)

        result = agent.process_message("Use the tool")

        assert result.success is True
        assert result.had_tool_calls is True
        assert len(result.tool_calls) == 1
        assert result.tool_calls[0]["name"] == "simple_tool"

    def test_conversation_tracks_messages(self, registry: ToolRegistry, text_response: LLMResponse) -> None:
        """Test that conversation state is maintained."""
        from assistant.agent.core import AgentCore
        provider = FakeProvider(responses=[text_response])
        router = FakeRouter(provider)
        agent = AgentCore(router=router, registry=registry)

        agent.process_message("First")
        agent.process_message("Second")

        assert agent.conversation.turn_count == 2

    def test_reset(self, registry: ToolRegistry, text_response: LLMResponse) -> None:
        """Test resetting conversation state."""
        from assistant.agent.core import AgentCore
        provider = FakeProvider(responses=[text_response])
        router = FakeRouter(provider)
        agent = AgentCore(router=router, registry=registry)

        agent.process_message("Hello")
        agent.reset()
        assert agent.conversation.message_count == 0

    def test_error_handling(self, registry: ToolRegistry) -> None:
        """Test that errors are handled gracefully."""
        from assistant.agent.core import AgentCore

        class BrokenProvider(FakeProvider):
            def generate(self, messages, tools=(), cancel=None):
                raise RuntimeError("LLM is down")

        provider = BrokenProvider()
        router = FakeRouter(provider)
        agent = AgentCore(router=router, registry=registry)

        result = agent.process_message("Hello")

        assert result.success is False
        assert result.error is not None
        result = AgentResult(response="Done", tool_calls=[{"name": "tool1"}])
        assert result.had_tool_calls is True

    def test_failure_result(self) -> None:
        result = AgentResult(response="Error", success=False, error="Failed")
        assert result.success is False
        assert result.error == "Failed"


class TestAgentMemory:
    """Memory injection into the Agent Core (ARCHITECTURE.md section 11)."""

    @pytest.fixture
    def memory(self):
        from pathlib import Path
        import tempfile

        from assistant.memory.database import Database
        from assistant.memory.manager import MemoryManager

        with tempfile.TemporaryDirectory() as tmp:
            db = Database(Path(tmp) / "agent.db")
            yield MemoryManager(db)
            # The SQLite handle must be released before the directory is
            # removed, otherwise Windows keeps agent.db locked (WinError 32).
            db.close()

    def _agent(self, registry: ToolRegistry, memory=None):
        from assistant.agent.core import AgentCore

        return AgentCore(
            router=FakeRouter(FakeProvider()), registry=registry, memory=memory
        )

    def test_memory_is_none_by_default(self, registry: ToolRegistry) -> None:
        agent = self._agent(registry)
        assert agent.memory is None

    def test_remember_without_memory_returns_none(self, registry: ToolRegistry) -> None:
        agent = self._agent(registry)
        assert agent.remember("fact") is None
        assert agent.forget("id") is False

    def test_remember_stores_entry(self, registry: ToolRegistry, memory) -> None:
        from assistant.memory.models import MemoryType

        agent = self._agent(registry, memory)
        entry_id = agent.remember("User likes tea", memory_type=MemoryType.PREFERENCE)
        assert entry_id is not None
        assert len(memory) == 1

    def test_forget_removes_entry(self, registry: ToolRegistry, memory) -> None:
        agent = self._agent(registry, memory)
        entry_id = agent.remember("temporary fact")
        assert agent.forget(entry_id) is True
        assert len(memory) == 0

    def test_prompt_includes_matching_memory(self, registry: ToolRegistry, memory) -> None:
        from assistant.memory.models import MemoryEntry

        memory.store(MemoryEntry(content="Project lives in OneDrive folder"))
        agent = self._agent(registry, memory)
        prompt = agent._build_system_prompt("Remind me about OneDrive")
        assert "OneDrive" in prompt

    def test_prompt_falls_back_when_no_keyword_matches(
        self, registry: ToolRegistry, memory
    ) -> None:
        """A full question never matches SQL LIKE, so the top entries are used."""
        from assistant.memory.models import MemoryEntry

        memory.store(MemoryEntry(content="User prefers Russian"))
        agent = self._agent(registry, memory)
        prompt = agent._build_system_prompt("what can you tell me?")
        assert "Russian" in prompt

    def test_prompt_unchanged_when_memory_empty(self, registry: ToolRegistry, memory) -> None:
        agent = self._agent(registry, memory)
        assert agent._build_system_prompt("anything") == agent.config.system_prompt

    def test_prompt_respects_entry_limit(self, registry: ToolRegistry, memory) -> None:
        from assistant.agent.core import AgentConfig, AgentCore
        from assistant.memory.models import MemoryEntry

        for i in range(10):
            memory.store(MemoryEntry(content=f"fact number {i}"))

        agent = AgentCore(
            router=FakeRouter(FakeProvider()),
            registry=registry,
            memory=memory,
            config=AgentConfig(memory_max_entries=2, memory_max_length=1000),
        )
        context = agent._collect_memory_context("fact number")
        assert len(context.splitlines()) <= 2

    def test_memory_failure_does_not_break_prompt(self, registry: ToolRegistry) -> None:
        class BrokenMemory:
            def search(self, *args, **kwargs):
                raise RuntimeError("db gone")

        from assistant.agent.core import AgentCore

        agent = AgentCore(
            router=FakeRouter(FakeProvider()),
            registry=registry,
            memory=BrokenMemory(),  # type: ignore[arg-type]
        )
        assert agent._build_system_prompt("hi") == agent.config.system_prompt


class TestProviderFailover:
    """A runtime failure must move on to the next provider.

    Rate limits, exhausted credits and network errors only appear when a
    request is actually sent, so the availability probe cannot rule them out.
    Without this the whole fallback chain was decorative: the first 429 ended
    the turn.
    """

    class Router(FakeRouter):
        def __init__(self, providers):
            super().__init__(providers[0])
            self._providers = providers

        def provider_chain(self, messages, *, requires_tools=False):
            return list(self._providers)

    @staticmethod
    def _failing(name: str, error: Exception) -> FakeProvider:
        class Failing(FakeProvider):
            def __init__(self) -> None:
                super().__init__(name=name)
                self.attempts = 0

            def generate(self, messages, tools=(), cancel=None):
                self.attempts += 1
                raise error

        return Failing()

    @staticmethod
    def _good(text: str, responses=None, name: str = "good"):
        if responses is not None:
            provider = FakeProvider(responses)
            provider.name = name
            return provider
        provider = FakeProvider(
            [LLMResponse(message=Message(role="assistant", content=text), model=name)]
        )
        provider.name = name
        return provider

    def test_falls_back_on_provider_error(self, registry: ToolRegistry) -> None:
        from assistant.agent.core import AgentCore
        from assistant.llm.base import ProviderError

        bad = self._failing("bad", ProviderError("HTTP 429 rate limited"))
        agent = AgentCore(router=self.Router([bad, self._good("из резерва")]), registry=registry)

        result = agent.process_message("привет")

        assert result.success is True
        assert result.response == "из резерва"
        assert result.model_used == "good"

    def test_falls_back_on_timeout(self, registry: ToolRegistry) -> None:
        from assistant.agent.core import AgentCore

        bad = self._failing("slow", TimeoutError("timed out"))
        agent = AgentCore(router=self.Router([bad, self._good("ok")]), registry=registry)

        assert agent.process_message("привет").response == "ok"

    def test_falls_back_on_os_error(self, registry: ToolRegistry) -> None:
        from assistant.agent.core import AgentCore

        bad = self._failing("down", OSError("connection refused"))
        agent = AgentCore(router=self.Router([bad, self._good("ok")]), registry=registry)

        assert agent.process_message("привет").response == "ok"

    def test_winner_is_reused_on_later_rounds(self, registry: ToolRegistry) -> None:
        """After a failover the loop must not retry the dead provider."""
        from assistant.agent.core import AgentCore
        from assistant.llm.base import ProviderError, ToolCall

        tool_response = LLMResponse(
            message=Message(
                role="assistant",
                content="",
                tool_calls=(ToolCall(id="1", name="simple_tool", arguments_json="{}"),),
            ),
            model="good",
        )
        final = LLMResponse(
            message=Message(role="assistant", content="готово"), model="good"
        )
        bad = self._failing("bad", ProviderError("429"))
        agent = AgentCore(
            router=self.Router([bad, self._good("", [tool_response, final])]),
            registry=registry,
        )

        result = agent.process_message("привет")

        assert result.response == "готово"
        assert bad.attempts == 1

    def test_all_providers_failing_reports_error(self, registry: ToolRegistry) -> None:
        from assistant.agent.core import AgentCore
        from assistant.llm.base import ProviderError

        a = self._failing("a", ProviderError("429"))
        b = self._failing("b", ProviderError("402"))
        agent = AgentCore(router=self.Router([a, b]), registry=registry)

        result = agent.process_message("привет")

        assert result.success is False
        assert "402" in (result.error or "")

    def test_cancellation_is_not_retried(self, registry: ToolRegistry) -> None:
        """A cancelled run is the user's decision, so it must propagate."""
        from assistant.agent.core import AgentCore
        from assistant.llm.base import OperationCancelled

        good = self._good("ok")
        bad = self._failing("bad", OperationCancelled("stopped"))
        agent = AgentCore(router=self.Router([bad, good]), registry=registry)

        result = agent.process_message("привет")
        assert result.success is False
        assert good._call_count == 0

class TestShortReason:
    """Provider errors carry whole API payloads; the console gets a summary."""

    @staticmethod
    def _reason(exc):
        from assistant.agent.core import AgentCore

        return AgentCore._short_reason(exc)

    def test_rate_limit(self) -> None:
        from assistant.llm.base import RateLimited

        exc = RateLimited('{"error":{"message":"Provider returned error","code":429}}')
        assert self._reason(exc) == "лимит запросов"

    def test_no_balance(self) -> None:
        from assistant.llm.base import ProviderError

        assert self._reason(ProviderError("HTTP 402 Insufficient Balance")) == (
            "нет средств на балансе"
        )

    def test_unauthorized(self) -> None:
        from assistant.llm.base import AuthError

        assert self._reason(AuthError("401 unauthorized")) == "неверный ключ"

    def test_timeout(self) -> None:
        assert self._reason(TimeoutError("timed out")) == "превышено время ожидания"

    def test_network(self) -> None:
        assert self._reason(OSError("connection refused")) == "нет связи с сервером"

    def test_unknown_is_truncated(self) -> None:
        from assistant.llm.base import ProviderError

        text = "x" * 500
        assert len(self._reason(ProviderError(text))) <= 60

    def test_empty_uses_class_name(self) -> None:
        from assistant.llm.base import ProviderError

        assert self._reason(ProviderError("")) == "ProviderError"


class TestProviderSwitchCallback:
    """The host application must learn about a failover in a readable form."""

    @staticmethod
    def _agent(registry, bad, good):
        from assistant.agent.core import AgentCore

        class Router:
            def select_provider(self, messages, *, requires_tools=False):
                return bad

            def provider_chain(self, messages, *, requires_tools=False):
                return [bad, good]

            def register_provider(self, provider) -> None:
                pass

        return AgentCore(router=Router(), registry=registry)

    @staticmethod
    def _good():
        provider = FakeProvider(
            [LLMResponse(message=Message(role="assistant", content="ok"), model="good")]
        )
        provider.name = "good"
        return provider

    @staticmethod
    def _failing(name, error):
        return TestProviderFailover._failing(name, error)

    def test_callback_receives_name_and_reason(self, registry: ToolRegistry) -> None:
        from assistant.llm.base import ProviderError

        bad = self._failing("openrouter:m", ProviderError("HTTP 429 rate limited"))
        seen: list[tuple[str, str]] = []
        agent = self._agent(registry, bad, self._good())
        agent._on_provider_switch = lambda name, reason: seen.append((name, reason))

        agent.process_message("привет")
        assert seen == [("openrouter:m", "лимит запросов")]

    def test_callback_failure_does_not_break_the_run(self, registry: ToolRegistry) -> None:
        from assistant.llm.base import ProviderError

        bad = self._failing("bad", ProviderError("429"))

        def boom(name, reason):
            raise ValueError("UI crashed")

        agent = self._agent(registry, bad, self._good())
        agent._on_provider_switch = boom

        result = agent.process_message("привет")
        assert result.success is True
        assert result.response == "ok"


class TestProviderChain:
    """DefaultRouter.provider_chain ordering and filtering."""

    @staticmethod
    def _providers():
        from assistant.llm.base import Capabilities

        class P(FakeProvider):
            def __init__(self, name, tools=True, available=True):
                super().__init__(name=name)
                self.capabilities = Capabilities(supports_tools=tools)
                self._available = available

            def is_available(self) -> bool:
                return self._available

        return [P("primary:x"), P("fallback:y"), P("extra:z", tools=False)]

    @staticmethod
    def _router(providers):
        from assistant.llm.router import DefaultRouter, RouterConfig

        router = DefaultRouter(
            RouterConfig(
                primary_provider="primary:x",
                fallback_providers=["fallback:y"],
            )
        )
        for p in providers:
            router.register_provider(p)
        return router

    def test_configured_order_first(self) -> None:
        chain = self._router(self._providers()).provider_chain([])
        assert [p.name for p in chain] == ["primary:x", "fallback:y", "extra:z"]

    def test_skips_unavailable(self) -> None:
        from assistant.llm.base import Capabilities

        class Down(FakeProvider):
            def __init__(self) -> None:
                super().__init__(name="fallback:y")
                self.capabilities = Capabilities(supports_tools=True)

            def is_available(self) -> bool:
                return False

        providers = self._providers()
        providers[1] = Down()
        chain = self._router(providers).provider_chain([])
        assert [p.name for p in chain] == ["primary:x", "extra:z"]

    def test_filters_by_tool_support(self) -> None:
        chain = self._router(self._providers()).provider_chain([], requires_tools=True)
        assert "extra:z" not in [p.name for p in chain]

    def test_keeps_non_tool_provider_without_requirement(self) -> None:
        chain = self._router(self._providers()).provider_chain([], requires_tools=False)
        assert "extra:z" in [p.name for p in chain]

    def test_raises_without_providers(self) -> None:
        from assistant.llm.router import DefaultRouter

        with pytest.raises(RuntimeError):
            DefaultRouter().provider_chain([])

    def test_base_router_chain_defaults_to_selected(self) -> None:
        """Routers without failover keep working through the default method."""

        class Only(FakeRouter):
            def provider_chain(self, messages, *, requires_tools=False):
                return super().provider_chain(messages, requires_tools=requires_tools)

        provider = FakeProvider()
        chain = Only(provider).provider_chain([])
        assert chain == [provider]


class TestKeywords:
    """Keyword extraction used for memory lookup."""

    def test_drops_stop_words(self) -> None:
        from assistant.agent.core import _keywords

        assert _keywords("what is the name of your project") == ["name", "project"]

    def test_drops_short_words(self) -> None:
        from assistant.agent.core import _keywords

        assert _keywords("a b cd") == []

    def test_keeps_cyrillic(self) -> None:
        from assistant.agent.core import _keywords

        assert _keywords("где лежит проект") == ["лежит", "проект"]

    def test_deduplicates(self) -> None:
        from assistant.agent.core import _keywords

        assert _keywords("project project project") == ["project"]

    def test_empty_input(self) -> None:
        from assistant.agent.core import _keywords

        assert _keywords("") == []