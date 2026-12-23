"""Shared adapter for the ``/chat/completions`` wire protocol.

Groq, NVIDIA (integrate.api.nvidia.com) and OpenRouter all speak this
protocol. The adapter translates the internal :class:`Message` /
:class:`ToolCall` / :class:`ToolSpec` types to and from it, so switching
provider mid-task keeps the same conversation and tool results.

Keys come from a :class:`KeyPool`: temporary failures rotate to the next key,
request errors (bad model, bad input) are raised at once.
"""
from __future__ import annotations

import json
import logging
from typing import Any, Iterator, Sequence

from assistant.config.secrets import ApiKey
from assistant.llm.base import (
    BadResponse,
    Capabilities,
    CancellationToken,
    OperationCancelled,
    LLMProvider,
    LLMResponse,
    Message,
    ModelNotFound,
    NoKeysAvailable,
    ToolCall,
    ToolSpec,
    Usage,
)
from assistant.llm.http import DEFAULT_TIMEOUT, get_json, post_json_ex, post_json_lines
from assistant.llm.keypool import KeyPool

logger = logging.getLogger(__name__)


def message_to_wire(msg: Message) -> dict[str, Any]:
    """Internal Message -> chat/completions message."""
    out: dict[str, Any] = {"role": msg.role, "content": msg.content or ""}
    if msg.tool_calls:
        out["tool_calls"] = [
            {
                "id": tc.id,
                "type": "function",
                "function": {"name": tc.name, "arguments": tc.arguments_json or "{}"},
            }
            for tc in msg.tool_calls
        ]
        # Some servers reject an empty string next to tool_calls.
        if not msg.content:
            out["content"] = None
    if msg.role == "tool" and msg.tool_call_id:
        out["tool_call_id"] = msg.tool_call_id
    return out


def tool_to_wire(t: ToolSpec) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": t.name,
            "description": t.description,
            "parameters": t.parameters or {"type": "object", "properties": {}},
        },
    }


def parse_tool_calls(raw_calls: Any) -> tuple[ToolCall, ...]:
    """chat/completions tool_calls -> internal ToolCall objects."""
    if not raw_calls:
        return ()
    calls: list[ToolCall] = []
    for idx, tc in enumerate(raw_calls):
        fn = tc.get("function") or {}
        args = fn.get("arguments")
        if isinstance(args, dict):
            args = json.dumps(args, ensure_ascii=False)
        calls.append(
            ToolCall(
                id=str(tc.get("id") or f"call_{idx}"),
                name=str(fn.get("name", "")),
                arguments_json=args or "{}",
            )
        )
    return tuple(calls)


class OpenAICompatibleProvider(LLMProvider):
    """One model of one provider, addressed as ``<provider>:<model>``."""

    provider_id: str = "compat"

    def __init__(
        self,
        *,
        provider_id: str,
        model: str,
        base_url: str,
        key_pool: KeyPool,
        capabilities: Capabilities | None = None,
        timeout: float = DEFAULT_TIMEOUT,
        extra_headers: dict[str, str] | None = None,
        extra_body: dict[str, Any] | None = None,
        max_output_tokens: int | None = None,
        free: bool = True,
    ) -> None:
        self.provider_id = provider_id
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.pool = key_pool
        self.timeout = timeout
        self.capabilities = capabilities or Capabilities(supports_tools=True, supports_streaming=True)
        self.name = f"{provider_id}:{model}"
        self._extra_headers = dict(extra_headers or {})
        self._extra_body = dict(extra_body or {})
        self.max_output_tokens = max_output_tokens
        self.free = free
        #: Set when the server answered 404 for this model.
        self.model_missing = False
        self.last_error = ""

    # --- request building --------------------------------------------------

    def _headers(self, key: ApiKey) -> dict[str, str]:
        return {"Authorization": f"Bearer {key.reveal()}", **self._extra_headers}

    def build_payload(
        self,
        messages: Sequence[Message],
        tools: Sequence[ToolSpec] = (),
        *,
        stream: bool = False,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": [message_to_wire(m) for m in messages],
            "stream": stream,
        }
        if tools and self.capabilities.supports_tools:
            payload["tools"] = [tool_to_wire(t) for t in tools]
            payload["tool_choice"] = "auto"
        if self.max_output_tokens:
            payload["max_tokens"] = self.max_output_tokens
        payload.update(self._extra_body)
        return payload

    # --- LLMProvider -------------------------------------------------------

    def generate(
        self,
        messages: Sequence[Message],
        tools: Sequence[ToolSpec] = (),
        cancel: CancellationToken | None = None,
    ) -> LLMResponse:
        if cancel:
            cancel.check()
        url = f"{self.base_url}/chat/completions"
        payload = self.build_payload(messages, tools)
        payload_tools = tools if "tools" in payload else ()

        def _send(key: ApiKey) -> _Raw:
            if cancel:
                cancel.check()
            data, headers = post_json_ex(url, payload, timeout=self.timeout, headers=self._headers(key),
                                         **({"cancel": cancel} if cancel else {}))
            return _Raw(data, headers)

        try:
            # Skips a key whose reported token allowance is too small (no pointless 429).
            size = sum(len(m.content or "") for m in messages) + sum(
                len(t.description) + len(str(t.parameters)) for t in payload_tools)
            raw = self.pool.call(_send, needed_tokens=size // 4)
        except ModelNotFound:
            self.model_missing = True
            self.last_error = "model not found for this account"
            raise
        except OperationCancelled:
            raise  # the user's decision, not a fault of the key or the model
        except Exception as exc:
            self.last_error = f"{type(exc).__name__}: {str(exc)[:160]}"
            raise
        self.last_error = ""
        assert isinstance(raw, _Raw)
        return self._parse(raw.data, raw.headers)

    def _parse(self, data: dict[str, Any], headers: dict[str, str]) -> LLMResponse:
        choices = data.get("choices") or []
        if not choices:
            err = data.get("error")
            raise BadResponse(f"no choices in response{': ' + str(err)[:200] if err else ''}")
        choice = choices[0]
        msg = choice.get("message") or {}
        calls = parse_tool_calls(msg.get("tool_calls"))
        usage_data = data.get("usage") or {}
        usage = Usage(
            int(usage_data.get("prompt_tokens") or 0),
            int(usage_data.get("completion_tokens") or 0),
        )
        return LLMResponse(
            message=Message(
                role="assistant",
                content=str(msg.get("content") or ""),
                tool_calls=calls,
            ),
            model=str(data.get("model", self.model)),
            finish_reason=str(choice.get("finish_reason") or "stop"),
            usage=usage,
            raw={"headers": headers},
        )

    def stream(
        self,
        messages: Sequence[Message],
        cancel: CancellationToken | None = None,
    ) -> Iterator[str]:
        url = f"{self.base_url}/chat/completions"
        payload = self.build_payload(messages, stream=True)
        state = next(iter(self.pool.candidates()))
        try:
            for chunk in post_json_lines(
                url, payload, timeout=self.timeout, headers=self._headers(state.key)
            ):
                if cancel:
                    cancel.check()
                choices = chunk.get("choices") or []
                if choices:
                    delta = (choices[0].get("delta") or {}).get("content")
                    if delta:
                        yield delta
        except Exception as exc:
            self.pool.report_failure(state, exc)
            raise
        self.pool.report_success(state)

    def is_available(self) -> bool:
        """Cheap local check (no network): a usable key and a known model."""
        return self.pool.has_usable_key() and not self.model_missing

    def probe(self) -> tuple[bool, str]:
        """Network check for the GUI: is the model listed for this key?"""
        try:
            state = next(iter(self.pool.candidates()))
        except NoKeysAvailable as exc:
            return False, str(exc)
        try:
            data = get_json(f"{self.base_url}/models", timeout=15.0, headers=self._headers(state.key))
        except Exception as exc:
            return False, f"{type(exc).__name__}: {str(exc)[:120]}"
        ids = {str(m.get("id")) for m in data.get("data", []) if isinstance(m, dict)}
        if ids and self.model not in ids:
            self.model_missing = True
            return False, "model not listed for this account"
        self.model_missing = False
        return True, "ok"


class _Raw:
    __slots__ = ("data", "headers")

    def __init__(self, data: dict[str, Any], headers: dict[str, str]) -> None:
        self.data = data
        self.headers = headers
