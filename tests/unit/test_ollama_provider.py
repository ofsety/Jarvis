"""Unit tests for the Ollama LLM provider."""
from __future__ import annotations

from unittest.mock import patch

import pytest

from assistant.llm.base import (
    Message,
    ProviderError,
    ToolSpec,
)
from assistant.llm.ollama import (
    OllamaProvider,
    _tool_to_ollama,
)


class TestToolConversion:
    """Tests for tool spec conversion."""

    def test_simple_tool(self) -> None:
        tool = ToolSpec(
            name="search",
            description="Search the web",
            parameters={"type": "object", "properties": {"query": {"type": "string"}}},
        )
        result = _tool_to_ollama(tool)
        assert result["type"] == "function"
        assert result["function"]["name"] == "search"
        assert result["function"]["description"] == "Search the web"
        assert "properties" in result["function"]["parameters"]


class TestOllamaProvider:
    """Tests for the OllamaProvider class."""

    def test_init_sets_capabilities(self) -> None:
        provider = OllamaProvider(model="llama3.2")
        assert provider.model == "llama3.2"
        assert provider.name == "ollama:llama3.2"
        assert provider.capabilities.supports_tools is True
        assert provider.capabilities.supports_streaming is True

    def test_init_custom_base_url(self) -> None:
        provider = OllamaProvider(model="llama3.2", base_url="http://localhost:8080")
        assert provider.base_url == "http://localhost:8080"

    def test_init_strips_trailing_slash(self) -> None:
        provider = OllamaProvider(model="llama3.2", base_url="http://localhost:8080/")
        assert provider.base_url == "http://localhost:8080"

    def test_default_num_ctx_is_small(self) -> None:
        """The default context must be small enough for a 2 GB GPU.

        Ollama's manifest value (up to 131072) does not fit and the server
        aborts the model load, so the provider must always send an explicit
        num_ctx.
        """
        provider = OllamaProvider(model="llama3.2")
        assert provider.num_ctx == 2048
        assert provider._options()["num_ctx"] == 2048

    def test_num_ctx_is_configurable(self) -> None:
        provider = OllamaProvider(model="llama3.2", num_ctx=1024)
        assert provider.num_ctx == 1024
        assert provider._options()["num_ctx"] == 1024

    def test_payload_always_sets_num_ctx(self) -> None:
        provider = OllamaProvider(model="llama3.2", num_ctx=512)
        messages = [Message(role="user", content="Hi")]
        payload = provider._payload(messages, stream=False)
        assert payload["options"]["num_ctx"] == 512

    def test_payload_includes_keep_alive(self) -> None:
        provider = OllamaProvider(model="llama3.2")
        messages = [Message(role="user", content="Hi")]
        payload = provider._payload(messages, stream=False)
        assert payload["keep_alive"] == "10m"

    def test_payload_omits_keep_alive_when_disabled(self) -> None:
        provider = OllamaProvider(model="llama3.2", keep_alive="")
        messages = [Message(role="user", content="Hi")]
        payload = provider._payload(messages, stream=False)
        assert "keep_alive" not in payload

    def test_default_timeout_is_long(self) -> None:
        """The socket must stay open long enough for a slow model load.

        Ollama probes the memory layout layer by layer on a small GPU and then
        runs part of the model on the CPU. Closing the socket early makes the
        server abort the load with HTTP 499, so the provider needs a timeout
        far above the shared HTTP default of 120s.
        """
        from assistant.llm.http import DEFAULT_TIMEOUT as HTTP_DEFAULT_TIMEOUT

        provider = OllamaProvider(model="llama3.2")
        assert provider.timeout > HTTP_DEFAULT_TIMEOUT
        assert provider.timeout >= 600.0

    def test_timeout_is_configurable(self) -> None:
        provider = OllamaProvider(model="llama3.2", timeout=42.0)
        assert provider.timeout == 42.0

    def test_generate_sends_num_ctx(self) -> None:
        """The context size must reach the server, otherwise the load hangs."""
        provider = OllamaProvider(model="llama3.2", num_ctx=1024)
        messages = [Message(role="user", content="Hello")]
        mock_response = {
            "message": {"role": "assistant", "content": "Hi"},
            "model": "llama3.2",
        }

        with patch("assistant.llm.ollama.post_json", return_value=mock_response) as mock:
            provider.generate(messages)

        payload = mock.call_args[0][1]
        assert payload["options"]["num_ctx"] == 1024

    def test_stream_sends_num_ctx(self) -> None:
        provider = OllamaProvider(model="llama3.2", num_ctx=768)
        messages = [Message(role="user", content="Hello")]
        chunks = [{"message": {"content": "Hi"}}]

        with patch(
            "assistant.llm.ollama.post_json_lines", return_value=iter(chunks)
        ) as mock:
            list(provider.stream(messages))

        payload = mock.call_args[0][1]
        assert payload["options"]["num_ctx"] == 768
        assert payload["stream"] is True

    def test_generate_success(self) -> None:
        """Test successful generation."""
        provider = OllamaProvider(model="llama3.2")
        messages = [Message(role="user", content="Hello")]

        mock_response = {
            "message": {"role": "assistant", "content": "Hi there!"},
            "model": "llama3.2",
            "prompt_eval_count": 10,
            "eval_count": 5,
        }

        with patch("assistant.llm.ollama.post_json", return_value=mock_response):
            result = provider.generate(messages)

        assert result.message.content == "Hi there!"
        assert result.message.role == "assistant"
        assert result.model == "llama3.2"
        assert result.usage.input_tokens == 10
        assert result.usage.output_tokens == 5
        assert result.finish_reason == "stop"

    def test_generate_with_tools(self) -> None:
        """Test generation with tool specifications."""
        provider = OllamaProvider(model="llama3.2")
        messages = [Message(role="user", content="Search for Python")]
        tools = [ToolSpec(name="search", description="Search the web")]

        mock_response = {
            "message": {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {"function": {"name": "search", "arguments": {"query": "Python"}}}
                ],
            },
            "model": "llama3.2",
        }

        with patch("assistant.llm.ollama.post_json", return_value=mock_response):
            result = provider.generate(messages, tools=tools)

        assert len(result.message.tool_calls) == 1
        assert result.message.tool_calls[0].name == "search"
        assert result.finish_reason == "tool_calls"

    def test_stream_success(self) -> None:
        """Test successful streaming."""
        provider = OllamaProvider(model="llama3.2")
        messages = [Message(role="user", content="Hello")]

        chunks = [
            {"message": {"content": "Hi"}},
            {"message": {"content": " there"}},
        ]

        with patch("assistant.llm.ollama.post_json_lines", return_value=iter(chunks)):
            result = list(provider.stream(messages))

        assert result == ["Hi", " there"]

    def test_stream_with_error_chunk(self) -> None:
        """Test that error chunks raise ProviderError."""
        provider = OllamaProvider(model="llama3.2")

        chunks = [{"error": "something went wrong"}]

        with patch("assistant.llm.ollama.post_json_lines", return_value=iter(chunks)):
            with pytest.raises(ProviderError):
                list(provider.stream([Message(role="user", content="Hi")]))

    def test_is_available_true(self) -> None:
        """Test availability check when server is up AND model is installed."""
        provider = OllamaProvider(model="llama3.2")
        with patch(
            "assistant.llm.ollama.get_json",
            return_value={"models": [{"name": "llama3.2:latest"}]},
        ) as mock:
            assert provider.is_available() is True
        # /api/tags is read-only: a POST would return 405.
        assert mock.call_args.args[0].endswith("/api/tags")

    def test_is_available_false_when_model_missing(self) -> None:
        """Server up but model not pulled must report unavailable."""
        provider = OllamaProvider(model="llama3.2")
        with patch(
            "assistant.llm.ollama.get_json",
            return_value={"models": [{"name": "qwen3:4b"}]},
        ):
            assert provider.is_available() is False

    def test_is_available_false(self) -> None:
        """Test availability check when server is down."""
        provider = OllamaProvider(model="llama3.2")
        with patch("assistant.llm.ollama.get_json", side_effect=Exception("refused")):
            assert provider.is_available() is False