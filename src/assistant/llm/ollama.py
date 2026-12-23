"""Ollama local LLM provider.

Implements the LLMProvider interface for Ollama's HTTP API
(https://ollama.com). Supports both generate and stream modes,
tool calling, and cancellation via the CancellationToken.
"""
from __future__ import annotations

import json
from typing import Any, Iterator, Sequence

from assistant.llm.base import (
    Capabilities,
    CancellationToken,
    OperationCancelled,
    LLMProvider,
    LLMResponse,
    Message,
    ProviderError,
    ToolCall,
    ToolSpec,
    Usage,
)
from assistant.llm.http import get_json, post_json, post_json_lines

DEFAULT_BASE_URL = "http://127.0.0.1:11434"

# Ollama defaults to the context length stored in the model manifest, which for
# some models is 131072 tokens. The resulting KV cache does not fit into a
# small GPU (e.g. 2 GB), the server aborts the load and returns HTTP 499, and
# the request looks like it hangs. Requesting a small context explicitly keeps
# the model loadable on modest hardware.
DEFAULT_NUM_CTX = 2048

# Keep the model resident between requests so follow-up questions in a
# conversation do not pay the multi-second load cost every time.
DEFAULT_KEEP_ALIVE = "10m"

# On a small GPU Ollama has to probe the memory layout layer by layer before it
# can start the model, and the model itself is partly evaluated on the CPU.
# That easily exceeds two minutes, and closing the socket early makes Ollama
# abort the load (HTTP 499, "client connection closed before llama-server
# finished loading"), which surfaces as an error instead of a slow answer.
DEFAULT_TIMEOUT = 900.0


def _message_to_ollama(msg: Message) -> dict[str, Any]:
    """Convert our normalized Message to Ollama's message format."""
    out: dict[str, Any] = {"role": msg.role, "content": msg.content}
    if msg.tool_calls:
        calls = []
        for tc in msg.tool_calls:
            try:
                args = json.loads(tc.arguments_json) if tc.arguments_json else {}
            except (ValueError, json.JSONDecodeError):
                args = {}
            calls.append({"function": {"name": tc.name, "arguments": args}})
        out["tool_calls"] = calls
    if msg.tool_call_id:
        out["tool_call_id"] = msg.tool_call_id
    if msg.name:
        out["name"] = msg.name
    return out


def _tool_to_ollama(t: ToolSpec) -> dict[str, Any]:
    """Convert our normalized ToolSpec to Ollama's tool format."""
    return {
        "type": "function",
        "function": {
            "name": t.name,
            "description": t.description,
            "parameters": t.parameters,
        },
    }


def _parse_tool_calls(raw_calls: Any) -> tuple[ToolCall, ...]:
    """Parse Ollama tool_calls into normalized ToolCall objects."""
    if not raw_calls:
        return ()
    calls: list[ToolCall] = []
    for idx, tc in enumerate(raw_calls):
        fn = tc.get("function") or {}
        try:
            raw_args = fn.get("arguments", {})
            if isinstance(raw_args, str):
                # Validate it's parseable JSON
                json.loads(raw_args)
                args = raw_args
            else:
                args = json.dumps(raw_args)
        except (ValueError, json.JSONDecodeError):
            args = "{}"
        calls.append(ToolCall(
            id=str(tc.get("id") or idx),
            name=str(fn.get("name", "")),
            arguments_json=args,
        ))
    return tuple(calls)


class OllamaProvider(LLMProvider):
    """Local LLM provider backed by an Ollama server."""

    def __init__(
        self,
        model: str,
        *,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = DEFAULT_TIMEOUT,
        supports_tools: bool = True,
        num_ctx: int = DEFAULT_NUM_CTX,
        keep_alive: str = DEFAULT_KEEP_ALIVE,
    ) -> None:
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.num_ctx = num_ctx
        self.keep_alive = keep_alive
        self.name = "ollama:" + model
        self._avail_cache: tuple[float, bool] | None = None
        self.capabilities = Capabilities(
            supports_tools=supports_tools,
            supports_streaming=True,
        )

    def _options(self) -> dict[str, Any]:
        """Build the Ollama ``options`` block.

        ``num_ctx`` must be set explicitly. Ollama otherwise falls back to the
        context length recorded in the model manifest (up to 131072 for some
        models); the resulting KV cache does not fit in a small GPU and the
        server aborts the load with HTTP 499, which looks like a hang.
        """
        return {"num_ctx": self.num_ctx}

    def _payload(
        self,
        messages: Sequence[Message],
        *,
        stream: bool,
        tools: Sequence[ToolSpec] = (),
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": [_message_to_ollama(m) for m in messages],
            "stream": stream,
            "options": self._options(),
        }
        if self.keep_alive:
            payload["keep_alive"] = self.keep_alive
        if tools:
            payload["tools"] = [_tool_to_ollama(t) for t in tools]
        return payload

    def generate(
        self,
        messages: Sequence[Message],
        tools: Sequence[ToolSpec] = (),
        cancel: CancellationToken | None = None,
    ) -> LLMResponse:
        """Generate a non-streaming response from Ollama."""
        if cancel:
            cancel.check()
        url = f"{self.base_url}/api/chat"
        payload = self._payload(messages, stream=False, tools=tools)
        try:
            data = post_json(url, payload, timeout=self.timeout, **({"cancel": cancel} if cancel else {}))
        except (ProviderError, OperationCancelled):
            raise
        except Exception as exc:
            raise ProviderError(type(exc).__name__ + ": " + str(exc)) from exc
        msg = data.get("message") or {}
        calls = _parse_tool_calls(msg.get("tool_calls"))
        usage = Usage(
            int(data.get("prompt_eval_count") or 0),
            int(data.get("eval_count") or 0),
        )
        reason = "tool_calls" if calls else "stop"
        return LLMResponse(
            message=Message(
                role=str(msg.get("role", "assistant")),
                content=str(msg.get("content", "")),
                tool_calls=calls,
            ),
            model=str(data.get("model", self.model)),
            finish_reason=reason,
            usage=usage,
            raw=data,
        )

    def stream(
        self,
        messages: Sequence[Message],
        cancel: CancellationToken | None = None,
    ) -> Iterator[str]:
        """Stream response chunks from Ollama."""
        if cancel:
            cancel.check()
        url = f"{self.base_url}/api/chat"
        payload = self._payload(messages, stream=True)
        for chunk in post_json_lines(url, payload, timeout=self.timeout):
            if cancel:
                cancel.check()
            if chunk.get("error"):
                raise ProviderError(str(chunk["error"]))
            delta = (chunk.get("message") or {}).get("content") or ""
            if delta:
                yield delta

    #: Seconds an availability answer is reused; the router asks per request.
    AVAILABILITY_TTL = 30.0

    def is_available(self) -> bool:
        import time

        now = time.monotonic()
        cached = getattr(self, "_avail_cache", None)
        if cached is not None and now - cached[0] < self.AVAILABILITY_TTL:
            return cached[1]
        result = self._probe_available()
        self._avail_cache = (now, result)
        return result

    def probe(self) -> tuple[bool, str]:
        self._avail_cache = None
        ok = self.is_available()
        return ok, "ok" if ok else "server down or model not pulled"

    def _probe_available(self) -> bool:
        """Check if Ollama server is reachable AND this model is installed.

        ``/api/tags`` is a read-only endpoint (GET). A running server with a
        missing model previously reported "available", then every request
        failed and the agent printed "all providers unavailable". Now the
        probe also checks that ``self.model`` is in the local tag list; when
        the list cannot be read, fall back to server reachability.
        """
        try:
            url = f"{self.base_url}/api/tags"
            data = get_json(url, timeout=5.0)
        except Exception:
            return False
        try:
            models = data.get("models") or []
            names = set()
            for entry in models:
                name = str(entry.get("name", "")).strip().lower()
                if name:
                    names.add(name)
                    names.add(name.split(":")[0])
            wanted = str(self.model or "").strip().lower()
            if wanted and names and wanted not in names and wanted.split(":")[0] not in names:
                return False
        except Exception:
            pass
        return True
