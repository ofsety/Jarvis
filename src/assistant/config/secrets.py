"""API key discovery from ``~/.config/jarvis/secrets.env``.

Format: any number of ``PROVIDER_API_KEY_N=value`` lines, for example::

    GROQ_API_KEY_1="..."
    GROQ_API_KEY_2="..."

N is any positive integer; keys are ordered by N. A bare
``PROVIDER_API_KEY`` is accepted as well and sorts first. Process environment
variables with the same names are merged in; when a name exists in both
places, the file value is kept (the file is the user's source of truth and is
never rewritten by the application).

The file is read with ``utf-8-sig`` so a BOM written by Notepad is ignored,
and CRLF line endings, ``export`` prefixes, quotes and ``#`` comments work.

Secrets never leave this module in printable form: :class:`ApiKey` masks
itself in ``repr``/``str``, and every discovered value is registered with the
log redaction filter.
"""
from __future__ import annotations

import hashlib
import logging
import os
import re
import threading
from dataclasses import dataclass, field
from pathlib import Path

logger = logging.getLogger(__name__)

#: Override for tests or portable installs.
SECRETS_ENV_VAR = "JARVIS_SECRETS_FILE"

_KEY_RE = re.compile(r"^([A-Z][A-Z0-9]*?)_API_KEY(?:_(\d+))?$")
_LINE_RE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$")

#: Providers whose keys are loaded by default.
SUPPORTED_PROVIDERS: tuple[str, ...] = ("NVIDIA", "GROQ", "CARTESIA", "OPENROUTER", "FISH")

_registered_secrets: set[str] = set()
_lock = threading.Lock()


def default_secrets_path() -> Path:
    """``~/.config/jarvis/secrets.env`` resolved through ``Path.home()``.

    On Windows ``Path.home()`` is ``%USERPROFILE%`` (e.g. ``C:\\Users\\name``),
    so the file lives in ``C:\\Users\\name\\.config\\jarvis\\secrets.env``.
    """
    override = os.environ.get(SECRETS_ENV_VAR)
    if override:
        return Path(os.path.expandvars(os.path.expanduser(override)))
    return Path.home() / ".config" / "jarvis" / "secrets.env"


@dataclass(frozen=True)
class ApiKey:
    """One API key. The value is only reachable through :meth:`reveal`."""

    provider: str
    index: int
    _value: str = field(repr=False, compare=True)
    source: str = "file"

    @property
    def label(self) -> str:
        """Human label without the secret, e.g. ``GROQ #2``."""
        return f"{self.provider} #{self.index}" if self.index else self.provider

    @property
    def env_name(self) -> str:
        suffix = f"_{self.index}" if self.index else ""
        return f"{self.provider}_API_KEY{suffix}"

    @property
    def fingerprint(self) -> str:
        """Stable non-reversible id: first 8 hex chars of SHA-256."""
        return hashlib.sha256(self._value.encode("utf-8")).hexdigest()[:8]

    @property
    def masked(self) -> str:
        """Length-only hint, safe for GUI: ``••••(51)``."""
        return f"••••({len(self._value)})"

    def reveal(self) -> str:
        """The secret value, for building request headers only."""
        return self._value

    def __repr__(self) -> str:
        return f"ApiKey({self.label}, fp={self.fingerprint})"

    __str__ = __repr__


def _unquote(raw: str) -> str:
    value = raw.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        return value[1:-1]
    # Strip an inline comment only for unquoted values.
    if " #" in value:
        value = value.split(" #", 1)[0].rstrip()
    return value


def parse_env_text(text: str) -> dict[str, str]:
    """Parse ``.env`` text into a dict (no variable expansion)."""
    values: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        match = _LINE_RE.match(line)
        if not match:
            continue
        values[match.group(1)] = _unquote(match.group(2))
    return values


def register_secret(value: str) -> None:
    """Make the log redaction filter mask ``value`` everywhere."""
    if value and len(value) >= 8:
        with _lock:
            _registered_secrets.add(value)


def registered_secrets() -> frozenset[str]:
    with _lock:
        return frozenset(_registered_secrets)


class SecretStore:
    """Discovered keys grouped by provider (``GROQ``, ``NVIDIA`` ...)."""

    def __init__(
        self,
        path: Path | None = None,
        environ: dict[str, str] | None = None,
        providers: tuple[str, ...] | None = SUPPORTED_PROVIDERS,
    ) -> None:
        self._path = path or default_secrets_path()
        # Only keys of supported providers are loaded; e.g. a leftover
        # ELEVENLABS_API_KEY in the Windows environment is ignored.
        self._allowed = {p.upper() for p in providers} if providers else None
        self._environ = environ if environ is not None else dict(os.environ)
        self._keys: dict[str, list[ApiKey]] = {}
        self._other: dict[str, str] = {}
        self.error: str = ""
        self.reload()

    @property
    def path(self) -> Path:
        return self._path

    @property
    def file_exists(self) -> bool:
        return self._path.is_file()

    def reload(self) -> None:
        """Re-read the file and the environment."""
        file_values: dict[str, str] = {}
        self.error = ""
        if self._path.is_file():
            try:
                file_values = parse_env_text(self._path.read_text(encoding="utf-8-sig"))
            except (OSError, UnicodeDecodeError) as exc:
                # Message only: never the content.
                self.error = f"cannot read secrets file: {type(exc).__name__}"
                logger.warning("Secrets file unreadable: %s", type(exc).__name__)
        else:
            self.error = "secrets file not found"

        merged: dict[str, tuple[str, str]] = {}
        for name, value in self._environ.items():
            if _KEY_RE.match(name):
                merged[name] = (value, "env")
        for name, value in file_values.items():  # file wins
            merged[name] = (value, "file")

        keys: dict[str, list[ApiKey]] = {}
        seen_values: dict[str, set[str]] = {}
        for name, (value, source) in merged.items():
            match = _KEY_RE.match(name)
            if not match or not value.strip():
                continue
            provider = match.group(1)
            if self._allowed is not None and provider not in self._allowed:
                continue
            index = int(match.group(2) or 0)
            value = value.strip()
            # The same key pasted twice would double-count its quota.
            if value in seen_values.setdefault(provider, set()):
                continue
            seen_values[provider].add(value)
            register_secret(value)
            keys.setdefault(provider, []).append(ApiKey(provider, index, value, source))
        for provider in keys:
            keys[provider].sort(key=lambda k: k.index)
        self._keys = keys
        self._other = {k: v for k, v in file_values.items() if not _KEY_RE.match(k)}
        for name, value in self._other.items():
            if any(word in name for word in ("SECRET", "TOKEN", "PASSWORD", "HASH")):
                register_secret(value)

    def keys(self, provider: str) -> list[ApiKey]:
        return list(self._keys.get(provider.upper(), []))

    def providers(self) -> list[str]:
        return sorted(self._keys)

    def get(self, name: str, default: str = "") -> str:
        """Non-key settings stored in the same file (e.g. TELEGRAM_API_ID)."""
        if name in self._other:
            return self._other[name]
        return self._environ.get(name, default)

    def summary(self) -> dict[str, int]:
        """Provider -> number of keys. Safe to log or display."""
        return {p: len(v) for p, v in sorted(self._keys.items())}

    def __repr__(self) -> str:
        return f"<SecretStore {self.summary()}>"


_default_store: SecretStore | None = None


def get_secret_store() -> SecretStore:
    global _default_store
    if _default_store is None:
        _default_store = SecretStore()
    return _default_store


def reset_secret_store() -> None:
    global _default_store
    _default_store = None
