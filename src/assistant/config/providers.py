"""Provider configuration: packaged defaults merged with the user file.

Defaults: ``assistant/config/providers.toml`` (shipped with the package).
User overrides: ``~/.config/jarvis/jarvis.toml`` (same structure). Tables are
merged recursively, lists and scalars replace the default value.
"""
from __future__ import annotations

import copy
import logging
import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

DEFAULTS_PATH = Path(__file__).with_name("providers.toml")
USER_CONFIG_ENV = "JARVIS_CONFIG_FILE"

#: Providers this build knows. Anything else in the config is ignored.
LLM_PROVIDERS = ("nvidia", "groq", "openrouter", "ollama")
CLOUD_PROVIDERS = ("nvidia", "groq", "openrouter", "cartesia", "fish")


def user_config_path() -> Path:
    override = os.environ.get(USER_CONFIG_ENV)
    if override:
        return Path(os.path.expandvars(os.path.expanduser(override)))
    return Path.home() / ".config" / "jarvis" / "jarvis.toml"


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = deep_merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


@dataclass(frozen=True)
class ModelConfig:
    provider: str
    model: str
    tools: bool = True
    context_window: int = 0
    max_input_tokens: int = 0
    free: bool = True
    #: Extra request fields, e.g. ``{"reasoning_effort": "low"}``.
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def ref(self) -> str:
        return f"{self.provider}:{self.model}"


@dataclass
class JarvisConfig:
    raw: dict[str, Any] = field(default_factory=dict)
    user_path: Path | None = None

    # --- policy ------------------------------------------------------------
    @property
    def allow_paid(self) -> bool:
        return bool(self.raw.get("policy", {}).get("allow_paid", False))

    # --- llm ---------------------------------------------------------------
    @property
    def llm(self) -> dict[str, Any]:
        return self.raw.get("llm", {})

    @property
    def chain(self) -> list[str]:
        return [str(x) for x in self.llm.get("chain", [])]

    @property
    def fast_chain(self) -> list[str]:
        """Models tried first for everyday questions (automatic mode only)."""
        return [str(x) for x in self.llm.get("fast", [])]

    @property
    def hedge_after_s(self) -> float:
        """Ask the next model too when the current one is silent this long (0 = never)."""
        return max(0.0, float(self.llm.get("hedge_after_s", 6)))

    @property
    def compaction_threshold(self) -> float:
        value = float(self.llm.get("compaction_threshold", 0.75))
        return min(0.95, max(0.3, value))

    @property
    def keep_recent_messages(self) -> int:
        return max(2, int(self.llm.get("keep_recent_messages", 8)))

    @property
    def max_output_tokens(self) -> int:
        return int(self.llm.get("max_output_tokens", 2048))

    def provider(self, name: str) -> dict[str, Any]:
        return dict(self.raw.get("providers", {}).get(name, {}))

    def provider_enabled(self, name: str) -> bool:
        return bool(self.provider(name).get("enabled", True))

    def model(self, ref: str) -> ModelConfig:
        """Resolve ``provider:model`` (model ids may contain ``:``)."""
        provider, _, model = ref.partition(":")
        section = self.provider(provider).get("models", {}).get(model, {})
        section = {**self.provider(provider).get("defaults", {}), **section}
        free = bool(section.get("free", True))
        if provider == "openrouter" and self.provider("openrouter").get("free_only", True):
            free = is_openrouter_free_id(model)
        return ModelConfig(
            provider=provider,
            model=model,
            tools=bool(section.get("tools", True)),
            context_window=int(section.get("context_window", 0)),
            max_input_tokens=int(section.get("max_input_tokens", 0)),
            free=free,
            extra=dict(section.get("extra") or {}),
        )

    def chain_models(self) -> list[ModelConfig]:
        out: list[ModelConfig] = []
        for ref in self.chain:
            provider = ref.partition(":")[0]
            if provider not in LLM_PROVIDERS:
                logger.warning("Unknown LLM provider in chain: %s", provider)
                continue
            out.append(self.model(ref))
        return out

    # --- voice -------------------------------------------------------------
    @property
    def stt(self) -> dict[str, Any]:
        return dict(self.raw.get("stt", {}))

    @property
    def tts(self) -> dict[str, Any]:
        return dict(self.raw.get("tts", {}))

    @property
    def voice(self) -> dict[str, Any]:
        return dict(self.raw.get("voice", {}))


def is_openrouter_free_id(model: str) -> bool:
    """OpenRouter free models carry ``:free``; ``openrouter/free`` routes to them."""
    return model.endswith(":free") or model == "openrouter/free"


def load_config(user_path: Path | None = None) -> JarvisConfig:
    with DEFAULTS_PATH.open("rb") as fh:
        raw = tomllib.load(fh)
    path = user_path or user_config_path()
    if path.is_file():
        try:
            with path.open("rb") as fh:
                raw = deep_merge(raw, tomllib.load(fh))
        except (OSError, tomllib.TOMLDecodeError) as exc:
            logger.warning("Ignoring invalid %s: %s", path, exc)
    return JarvisConfig(raw=raw, user_path=path)


def save_user_overrides(overrides: dict[str, Any], path: Path | None = None) -> Path:
    """Merge ``overrides`` into the user TOML file (GUI settings)."""
    target = path or user_config_path()
    current: dict[str, Any] = {}
    if target.is_file():
        try:
            with target.open("rb") as fh:
                current = tomllib.load(fh)
        except (OSError, tomllib.TOMLDecodeError):
            current = {}
    merged = deep_merge(current, overrides)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(dump_toml(merged), encoding="utf-8")
    return target


def _toml_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_toml_value(v) for v in value) + "]"
    text = str(value).replace("\\", "\\\\").replace('"', '\\"')
    return f'"{text}"'


def _toml_key(key: str) -> str:
    if key and all(c.isalnum() or c in "_-" for c in key):
        return key
    return '"' + key.replace('"', '\\"') + '"'


def dump_toml(data: dict[str, Any], prefix: str = "") -> str:
    """Tiny TOML writer for nested dicts of scalars/lists (no stdlib writer)."""
    lines: list[str] = []
    tables: list[tuple[str, dict[str, Any]]] = []
    for key, value in data.items():
        if isinstance(value, dict):
            tables.append((key, value))
        else:
            lines.append(f"{_toml_key(key)} = {_toml_value(value)}")
    out = "\n".join(lines)
    for key, value in tables:
        name = f"{prefix}.{_toml_key(key)}" if prefix else _toml_key(key)
        body = dump_toml(value, name)
        out += f"\n\n[{name}]\n{body}" if body.strip() else f"\n\n[{name}]"
    return out.strip() + "\n"
