# Core LLM contracts: types, errors, capabilities, base provider.
from __future__ import annotations

import logging
import queue
import re
import threading

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Callable, Iterator, Sequence, TypeVar

logger = logging.getLogger(__name__)
T = TypeVar("T")


class OperationCancelled(RuntimeError):
    pass


class ProviderError(RuntimeError):
    """Base class for provider failures.

    ``status`` is the HTTP status when one exists, ``retry_after`` the delay
    the server asked for (seconds), ``headers`` the response headers. The
    key pool and the router decide what to do from the subclass alone, so
    nothing upstream parses error strings.
    """

    #: Whether trying again (another key, later) can help.
    retriable: bool = True
    #: Whether the failure is specific to the API key that was used.
    key_specific: bool = False

    def __init__(
        self,
        message: str = "",
        *,
        status: int | None = None,
        retry_after: float | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.retry_after = retry_after
        self.headers = dict(headers or {})


class ProviderUnavailable(ProviderError):
    """Network failure, timeout or 5xx: the service is temporarily down."""


class RateLimited(ProviderError):
    """HTTP 429: too many requests for this key right now."""

    key_specific = True


class QuotaExhausted(ProviderError):
    """Credits or daily quota used up (402, or 429 with a quota marker)."""

    key_specific = True


class AuthError(ProviderError):
    """401/403: the key is invalid or lacks access. Never retried with it."""

    retriable = False
    key_specific = True


class ModelNotFound(ProviderError):
    """404 for the model: not served for this account or removed."""

    retriable = False


class ContextTooLong(ProviderError):
    """The request exceeds the model context or the per-request token cap."""

    retriable = False


class BadResponse(ProviderError):
    """4xx validation errors or unparseable responses."""

    retriable = False


class NoKeysAvailable(ProviderUnavailable):
    """Every key of a provider is cooling down or invalid."""


class PaidEndpointBlocked(ProviderError):
    """A request would hit a paid model/endpoint; blocked by policy."""

    retriable = False


class CancellationToken:
    """Cancellation flag that also wakes whoever is waiting.

    ``on_cancel`` callbacks run at once on :meth:`cancel` (on the caller's
    thread), so a blocking HTTP request can be dropped immediately instead of
    being noticed only after the model has answered. A child token
    (``CancellationToken(parent)``) is cancelled together with its parent, but
    not the other way round.
    """

    def __init__(self, parent: CancellationToken | None = None) -> None:
        self._evt = threading.Event()
        self._lock = threading.Lock()
        self._callbacks: list[Callable[[], None]] = []
        self._unlink = parent.on_cancel(self.cancel) if parent is not None else None

    def cancel(self) -> None:
        with self._lock:
            if self._evt.is_set():
                return
            self._evt.set()
            callbacks, self._callbacks = self._callbacks, []
        for fn in callbacks:
            try:
                fn()
            except Exception:  # one callback must not block the others
                logger.debug("cancel callback failed", exc_info=True)

    def on_cancel(self, fn: Callable[[], None]) -> Callable[[], None]:
        """Run ``fn`` on cancellation (now, if already cancelled). Returns a remover."""
        with self._lock:
            if not self._evt.is_set():
                self._callbacks.append(fn)

                def remove() -> None:
                    with self._lock:
                        if fn in self._callbacks:
                            self._callbacks.remove(fn)

                return remove
        fn()
        return lambda: None

    def detach(self) -> None:
        """Forget the parent (a finished child must not stay registered in it)."""
        if self._unlink is not None:
            self._unlink()
            self._unlink = None

    @property
    def cancelled(self) -> bool:
        return self._evt.is_set()

    def check(self) -> None:
        if self.cancelled:
            raise OperationCancelled("cancelled")


def run_cancellable(fn: Callable[[], T], cancel: CancellationToken | None) -> T:
    """Run a blocking ``fn``; on cancellation stop waiting for it at once.

    The work runs on a daemon thread. After a cancellation that thread is
    abandoned and its result dropped.
    """
    if cancel is None:
        return fn()
    cancel.check()
    box: queue.SimpleQueue[tuple[bool, Any] | None] = queue.SimpleQueue()

    def work() -> None:
        try:
            box.put((True, fn()))
        except BaseException as exc:  # handed over to the waiting thread
            box.put((False, exc))

    remove = cancel.on_cancel(lambda: box.put(None))
    threading.Thread(target=work, daemon=True, name="cancellable").start()
    try:
        item = box.get()
    finally:
        remove()
    if item is None or cancel.cancelled:
        raise OperationCancelled("cancelled")
    ok, value = item
    if not ok:
        raise value
    return value


@dataclass(frozen=True)
class Capabilities:
    supports_tools: bool = False
    supports_streaming: bool = False
    #: Model context window in tokens (0 = unknown).
    context_window: int = 0
    #: Practical input budget per request (rate limits can make it much
    #: smaller than the window, e.g. Groq free tier: 8000 tokens/minute).
    max_input_tokens: int = 0

    @property
    def input_budget(self) -> int:
        """Tokens a single request may use for input (0 = unknown)."""
        values = [v for v in (self.context_window, self.max_input_tokens) if v > 0]
        return min(values) if values else 0


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments_json: str = '{}'


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str = ''
    parameters: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Message:
    role: str
    content: str = ''
    tool_calls: tuple[ToolCall, ...] = ()
    tool_call_id: str | None = None
    name: str | None = None


@dataclass(frozen=True)
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0

    @property
    def total(self) -> int:
        return self.input_tokens + self.output_tokens

_QUOTA_MARKERS = (
    "insufficient", "quota", "credit", "balance", "exhausted", "billing",
    "requests per day", "rpd", "tokens per day", "tpd",
)
_TRY_AGAIN = re.compile(r"try again in ((?:[\d.]+(?:ms|h|m|s))+)")
_SECONDS = {"ms": 0.001, "s": 1.0, "m": 60.0, "h": 3600.0}
_CONTEXT_MARKERS = (
    "context length", "context_length", "maximum context", "too many tokens",
    "reduce the length", "request too large", "prompt is too long",
)


def parse_retry_after(headers: dict[str, str] | None) -> float | None:
    """Read ``Retry-After`` (seconds) from response headers, if present."""
    if not headers:
        return None
    for key, value in headers.items():
        if key.lower() == "retry-after":
            try:
                return max(0.0, float(str(value).strip()))
            except ValueError:
                return None
    return None


def error_for_status(
    code: int,
    detail: str,
    headers: dict[str, str] | None = None,
) -> ProviderError:
    """Map an HTTP error to the provider error taxonomy."""
    retry_after = parse_retry_after(headers)
    lowered = (detail or "").lower()
    kwargs = {"status": code, "retry_after": retry_after, "headers": headers}
    if code in (401, 403):
        return AuthError("auth failed: " + detail, **kwargs)
    if code == 402:
        return QuotaExhausted("payment required: " + detail, **kwargs)
    if code == 413 or any(m in lowered for m in _CONTEXT_MARKERS):
        return ContextTooLong("request too large: " + detail, **kwargs)
    if code == 429:
        soon = _TRY_AGAIN.search(lowered)
        if soon:  # Groq names the wait; its per-minute message also links to "billing"
            wait = sum(float(n) * _SECONDS[u] for n, u in re.findall(r"([\d.]+)(ms|h|m|s)", soon.group(1)))
            if retry_after is None:
                kwargs["retry_after"] = wait
            return RateLimited("rate limited: " + detail, **kwargs)
        if any(m in lowered for m in _QUOTA_MARKERS):
            return QuotaExhausted("quota exhausted: " + detail, **kwargs)
        return RateLimited("rate limited: " + detail, **kwargs)
    if code == 404:
        return ModelNotFound("not found: " + detail, **kwargs)
    if code in (408, 425) or code >= 500:
        return ProviderUnavailable("server " + str(code) + ": " + detail, **kwargs)
    return BadResponse("http " + str(code) + ": " + detail, **kwargs)


@dataclass(frozen=True)
class LLMResponse:
    message: Message
    model: str = ''
    finish_reason: str = 'stop'
    usage: Usage = field(default_factory=Usage)
    raw: dict[str, Any] = field(default_factory=dict)


class LLMProvider(ABC):
    name: str = 'provider'
    model: str = ''
    capabilities: Capabilities = Capabilities()

    @abstractmethod
    def generate(
        self,
        messages: Sequence[Message],
        tools: Sequence[ToolSpec] = (),
        cancel: CancellationToken | None = None,
    ) -> LLMResponse:
        ...

    def stream(
        self, messages: Sequence[Message],
        cancel: CancellationToken | None = None,
    ) -> Iterator[str]:
        raise NotImplementedError

    def is_available(self) -> bool:
        return True
