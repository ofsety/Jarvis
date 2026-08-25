"""Layered application settings.

Loading priority (lowest to highest):

1. Built-in defaults defined in :class:`Settings`.
2. ``config.toml`` in the project root (flat key/value pairs).
3. Environment variables: values from the ``.env`` file fill only gaps
   (real process environment variables always win).

Recognised setting keys:

- ``log_level`` -- one of DEBUG, INFO, WARNING, ERROR, CRITICAL;
- ``data_dir``  -- base directory for runtime data (logs, database, cache).

Every key can be overridden through an environment variable with the
``ASSISTANT_`` prefix, e.g. ``ASSISTANT_LOG_LEVEL``, ``ASSISTANT_DATA_DIR``.
Relative ``data_dir`` values are resolved against the project root.
Unknown keys and unknown ``ASSISTANT_*`` variables are logged as warnings
and ignored, so a typo cannot silently break startup.
"""

from __future__ import annotations

import logging
import os
import tomllib
from collections import ChainMap
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

ENV_PREFIX = "ASSISTANT_"

RESERVED_ENV_VARS = frozenset({"ASSISTANT_CONFIG", "ASSISTANT_ENV_FILE"})

VALID_LOG_LEVELS: tuple[str, ...] = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")

_KNOWN_FIELDS: tuple[str, ...] = ("log_level", "data_dir")

_DEFAULT_CONFIG_FILE = "config.toml"
_DEFAULT_ENV_FILE = ".env"
_SINGLE_QUOTE = chr(39)
_QUOTE_CHARS = (chr(34), _SINGLE_QUOTE)


@dataclass(frozen=True)
class Settings:
    """Immutable application settings (Block 1 subset)."""

    log_level: str = "INFO"
    data_dir: Path = Path("data")

    @property
    def logs_dir(self) -> Path:
        """Directory for rotating log files."""
        return self.data_dir / "logs"

    @property
    def database_path(self) -> Path:
        """Path of the future SQLite database."""
        return self.data_dir / "database" / "assistant.db"

    @property
    def cache_dir(self) -> Path:
        """Directory for disposable runtime cache data."""
        return self.data_dir / "cache"


def _resolve_path(raw: str | os.PathLike[str], *, base_dir: Path) -> Path:
    expanded = os.path.expandvars(os.path.expanduser(str(raw)))
    candidate = Path(expanded)
    if not candidate.is_absolute():
        candidate = base_dir / candidate
    return candidate


def _effective_environment(
    environ: Mapping[str, str],
    env_file_values: Mapping[str, str],
) -> Mapping[str, str]:
    """Merge real environment with ``.env`` values (dotenv semantics).
    Real environment always wins; the ``.env`` file only fills gaps.
    """
    gap_fillers = {k: v for k, v in env_file_values.items() if k not in environ}
    return ChainMap(dict(environ), gap_fillers)


def parse_env_file(path: Path) -> dict[str, str]:
    """Parse a minimal ``.env`` file.
    KEY=VALUE lines; blank lines and #-comments are ignored;
    surrounding quote pairs on values are stripped;
    a missing file yields an empty mapping.
    """
    if not path.is_file():
        return {}
    result: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped[0] == "#":
            continue
        key, separator, value = stripped.partition("=")
        if not separator:
            continue
        value = value.strip()
        if len(value) > 1 and value[0] == value[-1] and value[0] in _QUOTE_CHARS:
            value = value[1:-1]
        key = key.strip()
        if key:
            result[key] = value
    return result


def _coerce_log_level(raw: Any) -> str:
    level = str(raw).strip().upper()
    if level not in VALID_LOG_LEVELS:
        allowed = ", ".join(VALID_LOG_LEVELS)
        raise ValueError(f"Invalid log_level {raw!r}. Expected one of: {allowed}.")
    return level


def load_settings(
    *,
    project_root: str | os.PathLike[str] | None = None,
    config_file: str | os.PathLike[str] | None = None,
    env_file: str | os.PathLike[str] | None = None,
    environ: Mapping[str, str] | None = None,
) -> Settings:
    """Load settings from defaults, TOML file and environment layers.
    Keyword arguments exist mainly for tests; production code calls this
    without arguments, resolving paths against current directory.
    """
    root = Path(project_root) if project_root is not None else Path.cwd()
    process_env = os.environ if environ is None else environ

    if env_file is not None:
        env_path = _resolve_path(env_file, base_dir=root)
    elif (raw := process_env.get("ASSISTANT_ENV_FILE")) is not None:
        env_path = _resolve_path(raw, base_dir=root)
    else:
        env_path = root / _DEFAULT_ENV_FILE

    env = _effective_environment(process_env, parse_env_file(env_path))

    if config_file is not None:
        config_path = _resolve_path(config_file, base_dir=root)
    elif (raw := env.get("ASSISTANT_CONFIG")) is not None:
        config_path = _resolve_path(raw, base_dir=root)
    else:
        config_path = root / _DEFAULT_CONFIG_FILE
    values: dict[str, Any] = {}
    if config_path.is_file():
        with config_path.open("rb") as handle:
            document = tomllib.load(handle)
        for key, raw_value in document.items():
            if key in _KNOWN_FIELDS:
                values[key] = raw_value
            else:
                logger.warning("Unknown key %r in %s is ignored.", key, config_path)

    for field_name in _KNOWN_FIELDS:
        env_key = ENV_PREFIX + field_name.upper()
        env_value = env.get(env_key)
        if env_value is not None:
            values[field_name] = env_value
    for env_key in sorted(env):
        if env_key.startswith(ENV_PREFIX) and env_key not in RESERVED_ENV_VARS:
            unknown_name = env_key[len(ENV_PREFIX):].lower()
            if unknown_name not in _KNOWN_FIELDS:
                logger.warning("Unknown environment variable %s is ignored.", env_key)

    return Settings(
        log_level=_coerce_log_level(values.get("log_level", "INFO")),
        data_dir=_resolve_path(values.get("data_dir", "data"), base_dir=root),
    )
