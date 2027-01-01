"""Per-provider API key pool with cooldowns and exponential backoff.

Several keys of one provider are tried in order; a key that hits a temporary
limit cools down and the next one is used. Notes on honesty:

* Keys of the same account usually share one quota. The pool does not try
  to defeat provider limits: a cooling key is left alone until its cooldown
  (``Retry-After`` or the reset header) passes.
* An invalid key (401/403) is disabled for the session and never retried.
* Exhausted credit/daily quota (402, quota 429) gets a long cooldown.

The pool is shared by LLM, STT and TTS adapters of the same provider. Each
LLM uses :meth:`KeyPool.scoped`: same keys, separate health, so one model
that hangs does not switch the others off. Limits (429, quota) are passed on
to every model of the provider, except where the provider counts them per
model (Groq documents and reports them that way).
"""
from __future__ import annotations

import logging
import re
import threading
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Callable, Iterator

from assistant.config.secrets import ApiKey
from assistant.llm.base import (
    AuthError,
    NoKeysAvailable,
    ProviderError,
    QuotaExhausted,
    RateLimited,
)

logger = logging.getLogger(__name__)

BACKOFF_BASE = 2.0
BACKOFF_MAX = 300.0
QUOTA_COOLDOWN = 3600.0


class KeyStatus(Enum):
    OK = "ok"
    COOLING = "cooling"
    EXHAUSTED = "exhausted"
    INVALID = "invalid"


_DURATION_RE = re.compile(r"(\d+(?:\.\d+)?)(ms|h|m|s)")


def parse_duration(text: str) -> float | None:
    """Parse Groq reset values such as ``14m24s``, ``3.255s``, ``120ms``."""
    if not text:
        return None
    raw = str(text).strip()
    try:
        return float(raw)
    except ValueError:
        pass
    total = 0.0
    found = False
    for number, unit in _DURATION_RE.findall(raw):
        found = True
        value = float(number)
        total += {"ms": value / 1000, "s": value, "m": value * 60, "h": value * 3600}[unit]
    return total if found else None


@dataclass
class KeyState:
    key: ApiKey
    status: KeyStatus = KeyStatus.OK
    cooldown_until: float = 0.0
    consecutive_failures: int = 0
    successes: int = 0
    failures: int = 0
    last_error: str = ""
    last_used: float = 0.0
    # Rate-limit snapshot from response headers (None = unknown).
    remaining_requests: int | None = None
    remaining_tokens: int | None = None
    tokens_reset_at: float = 0.0
    requests_reset_at: float = 0.0

    def usable(self, now: float, needed_tokens: int = 0) -> bool:
        if self.status is KeyStatus.INVALID:
            return False
        if self.cooldown_until > now:
            return False
        if (
            needed_tokens
            and self.remaining_tokens is not None
            and self.remaining_tokens < needed_tokens
            and self.tokens_reset_at > now
        ):
            return False
        return True

    def snapshot(self, now: float | None = None) -> dict[str, object]:
        """Public status without the secret (for GUI and logs)."""
        now = now or time.time()
        status = self.status
        if status is KeyStatus.OK and self.cooldown_until > now:
            status = KeyStatus.COOLING
        return {
            "label": self.key.label,
            "fingerprint": self.key.fingerprint,
            "masked": self.key.masked,
            "status": status.value,
            "cooldown_s": max(0.0, round(self.cooldown_until - now, 1)),
            "successes": self.successes,
            "failures": self.failures,
            "last_error": self.last_error,
            "remaining_requests": self.remaining_requests,
            "remaining_tokens": self.remaining_tokens,
        }


@dataclass
class KeyPool:
    """Thread-safe rotation over one provider's keys."""

    provider: str
    keys: list[ApiKey]
    clock: Callable[[], float] = time.time
    on_event: Callable[[str, dict[str, object]], None] | None = None
    _states: list[KeyState] = field(init=False)
    _lock: threading.Lock = field(init=False, default_factory=threading.Lock)
    _scopes: dict[str, "KeyPool"] = field(init=False, default_factory=dict)
    _parent: "KeyPool | None" = field(init=False, default=None, repr=False)
    _own_limits: bool = field(init=False, default=True)

    def __post_init__(self) -> None:
        self._states = [KeyState(k) for k in self.keys]

    def scoped(self, name: str, *, own_limits: bool = False) -> "KeyPool":
        """The same keys with separate health for ``name`` (a model); with
        ``own_limits`` the provider also counts its rate limits per model."""
        pool = self._scopes.get(name)
        if pool is None:
            pool = KeyPool(self.provider, self.keys, clock=self.clock, on_event=self.on_event)
            pool._parent = self
            pool._own_limits = own_limits
            self._scopes[name] = pool
        return pool

    def refresh(self, keys: list[ApiKey]) -> None:
        """The keys file was changed: new keys join, removed ones go, the rest keep their health."""
        with self._lock:
            known = {s.key.reveal(): s for s in self._states}
            states = []
            for key in keys:
                state = known.get(key.reveal()) or KeyState(key)
                state.key = key  # its number may be another one now
                states.append(state)
            self.keys, self._states = list(keys), states
        for pool in self._scopes.values():
            pool.refresh(keys)

    def mark_invalid(self, state: KeyState, error: Exception) -> None:
        """The provider refused this key in a check the user is looking at: no event is needed."""
        with self._lock:
            state.status, state.cooldown_until, state.last_error = KeyStatus.INVALID, float("inf"), _short(error)
            index = self._states.index(state) if state in self._states else None
        if index is not None:
            self._share(index, state)

    @property
    def states(self) -> list[KeyState]:
        return list(self._states)

    def _share(self, index: int, source: KeyState) -> None:
        """What is true of the key itself holds for every model of the provider."""
        for pool in (self, *self._scopes.values()):
            state = pool._states[index]
            if state is not source and state.status is not KeyStatus.INVALID:
                state.status, state.last_error = source.status, source.last_error
                state.cooldown_until = max(state.cooldown_until, source.cooldown_until)

    def __len__(self) -> int:
        return len(self._states)

    @property
    def has_keys(self) -> bool:
        return bool(self._states)

    def has_usable_key(self, needed_tokens: int = 0) -> bool:
        now = self.clock()
        with self._lock:
            return any(s.usable(now, needed_tokens) for s in self._states)

    def next_ready_in(self) -> float | None:
        """Seconds until some key becomes usable (None if all invalid)."""
        now = self.clock()
        with self._lock:
            waits = [
                max(0.0, s.cooldown_until - now)
                for s in self._states
                if s.status is not KeyStatus.INVALID
            ]
        return min(waits) if waits else None

    def candidates(self, needed_tokens: int = 0) -> Iterator[KeyState]:
        """Usable keys, least recently failed first. Each yielded once."""
        now = self.clock()
        with self._lock:
            ready = [s for s in self._states if s.usable(now, needed_tokens)]
            # Prefer healthy keys, then the one used longest ago (spreads load).
            ready.sort(key=lambda s: (s.consecutive_failures, s.last_used))
        if not ready:
            raise NoKeysAvailable(self._unavailable_reason())
        yield from ready

    def _unavailable_reason(self) -> str:
        if not self._states:
            return f"{self.provider}: no API keys configured"
        wait = self.next_ready_in()
        if wait is None:
            return f"{self.provider}: all keys invalid"
        return f"{self.provider}: all keys cooling down ({wait:.0f}s)"

    # --- reporting ---------------------------------------------------------

    def report_success(self, state: KeyState, headers: dict[str, str] | None = None) -> None:
        now = self.clock()
        with self._lock:
            state.status = KeyStatus.OK
            state.consecutive_failures = 0
            state.successes += 1
            state.last_used = now
            state.last_error = ""
            if headers:
                self._apply_headers(state, headers, now)

    def report_failure(self, state: KeyState, error: Exception) -> None:
        now = self.clock()
        with self._lock:
            state.failures += 1
            state.consecutive_failures += 1
            state.last_used = now
            state.last_error = _short(error)
            headers = getattr(error, "headers", None) or {}
            if headers:
                self._apply_headers(state, headers, now)
            retry_after = getattr(error, "retry_after", None)
            if isinstance(error, AuthError):
                state.status = KeyStatus.INVALID
                state.cooldown_until = float("inf")
            elif isinstance(error, QuotaExhausted):
                state.status = KeyStatus.EXHAUSTED
                state.cooldown_until = now + max(retry_after or 0.0, QUOTA_COOLDOWN)
            elif isinstance(error, RateLimited):
                delay = retry_after if retry_after is not None else self._backoff(state)
                reset = max(state.requests_reset_at, 0.0) if state.remaining_requests == 0 else 0.0
                state.status = KeyStatus.COOLING
                state.cooldown_until = max(now + delay, reset)
            else:
                # Server/network trouble: short exponential backoff.
                state.status = KeyStatus.COOLING
                state.cooldown_until = now + self._backoff(state)
            event = state.snapshot(now)
        index = next((i for i, s in enumerate(self._states) if s is state), None)
        if index is not None and (isinstance(error, AuthError) or (
                isinstance(error, (RateLimited, QuotaExhausted)) and self._parent is not None and not self._own_limits)):
            (self._parent or self)._share(index, state)
        logger.warning(
            "%s key %s -> %s (%s)", self.provider, state.key.label, event["status"],
            state.last_error,
        )
        if self.on_event:
            try:
                self.on_event("key_status", {"provider": self.provider, **event})
            except Exception:  # pragma: no cover - UI must not break requests
                logger.debug("key event callback failed", exc_info=True)

    @staticmethod
    def _backoff(state: KeyState) -> float:
        exponent = max(0, state.consecutive_failures - 1)
        return min(BACKOFF_MAX, BACKOFF_BASE * (2 ** exponent))

    @staticmethod
    def _apply_headers(state: KeyState, headers: dict[str, str], now: float) -> None:
        lower = {k.lower(): v for k, v in headers.items()}
        rem_req = lower.get("x-ratelimit-remaining-requests")
        rem_tok = lower.get("x-ratelimit-remaining-tokens")
        if rem_req is not None:
            try:
                state.remaining_requests = int(float(rem_req))
            except ValueError:
                pass
        if rem_tok is not None:
            try:
                state.remaining_tokens = int(float(rem_tok))
            except ValueError:
                pass
        reset_tok = parse_duration(lower.get("x-ratelimit-reset-tokens", ""))
        if reset_tok is not None:
            state.tokens_reset_at = now + reset_tok
        reset_req = parse_duration(lower.get("x-ratelimit-reset-requests", ""))
        if reset_req is not None:
            state.requests_reset_at = now + reset_req
        if state.remaining_requests == 0 and state.requests_reset_at > now:
            state.status = KeyStatus.COOLING
            state.cooldown_until = max(state.cooldown_until, state.requests_reset_at)

    # --- views -------------------------------------------------------------

    def snapshot(self) -> list[dict[str, object]]:
        now = self.clock()
        with self._lock:
            rows = [s.snapshot(now) for s in self._states]
        for name, pool in self._scopes.items():
            for row, part in zip(rows, pool.snapshot(), strict=False):
                row["successes"] += part["successes"]  # type: ignore[operator]
                row["failures"] += part["failures"]  # type: ignore[operator]
                row["last_error"] = row["last_error"] or part["last_error"]
                row.setdefault("models", {})[name] = {  # type: ignore[index]
                    k: part[k] for k in ("status", "cooldown_s", "remaining_requests", "remaining_tokens")}
        return rows

    def reset(self) -> None:
        """Forget cooldowns (manual "re-check" from the GUI). Keeps INVALID."""
        with self._lock:
            for s in self._states:
                if s.status is not KeyStatus.INVALID:
                    s.status = KeyStatus.OK
                    s.cooldown_until = 0.0
                    s.consecutive_failures = 0
        for pool in self._scopes.values():
            pool.reset()

    def call(self, fn: Callable[[ApiKey], object], *, needed_tokens: int = 0) -> object:
        """Run ``fn(key)`` with rotation: next key on key-specific/temporary
        errors, immediate re-raise on request errors (bad model, bad input)."""
        last: Exception | None = None
        for state in self.candidates(needed_tokens):
            try:
                result = fn(state.key)
            except ProviderError as exc:
                if not exc.retriable and not exc.key_specific:
                    raise
                self.report_failure(state, exc)
                last = exc
                continue
            headers = getattr(result, "headers", None)
            self.report_success(state, headers if isinstance(headers, dict) else None)
            return result
        if last is not None:
            raise last
        raise NoKeysAvailable(self._unavailable_reason())  # pragma: no cover


def _short(error: Exception) -> str:
    name = type(error).__name__
    status = getattr(error, "status", None)
    text = str(error).splitlines()[0][:120] if str(error) else ""
    return f"{name}{f' {status}' if status else ''}: {text}"
