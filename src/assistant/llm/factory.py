"""Build key pools and LLM providers from configuration + secrets."""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Callable

from assistant.config.providers import CLOUD_PROVIDERS, JarvisConfig, ModelConfig, load_config
from assistant.config.secrets import SecretStore, get_secret_store
from assistant.llm.base import Capabilities, LLMProvider, PaidEndpointBlocked
from assistant.llm.keypool import KeyPool
from assistant.llm.ollama import OllamaProvider
from assistant.llm.openai_compat import OpenAICompatibleProvider
from assistant.llm.openrouter import OpenRouterProvider
from assistant.llm.router import DefaultRouter, RouterConfig

logger = logging.getLogger(__name__)

EventCallback = Callable[[str, dict[str, object]], None]


@dataclass
class ChainEntry:
    """One configured chain slot and why it is (not) active."""

    ref: str
    provider: LLMProvider | None
    status: str  # "ready" | "no_keys" | "disabled" | "blocked_paid" | "error"
    detail: str = ""


@dataclass
class ProviderSet:
    config: JarvisConfig
    secrets: SecretStore
    pools: dict[str, KeyPool] = field(default_factory=dict)
    chain: list[ChainEntry] = field(default_factory=list)

    @property
    def llm_providers(self) -> list[LLMProvider]:
        return [e.provider for e in self.chain if e.provider is not None]

    def pool(self, provider: str) -> KeyPool:
        return self.pools[provider]

    def refresh(self) -> bool:
        """Read the keys file again. Pools and working models stay the same objects: whoever holds them
        (speech, screen) sees the new keys. True if a key was added or removed."""
        self.secrets.reload()
        changed = False
        for name, pool in self.pools.items():
            keys = self.secrets.keys(name.upper())
            if [k.fingerprint for k in keys] != [k.fingerprint for k in pool.keys]:
                pool.refresh(keys)
                changed = True
        if changed:
            self.rebuild()
        return changed

    def rebuild(self) -> None:
        """The chain again from the configuration; models that were there stay the same objects."""
        old = {e.ref: e for e in self.chain if e.provider is not None}
        _build_chain(self)
        self.chain = [old[e.ref] if e.provider is not None and e.ref in old else e for e in self.chain]

    def build_router(self) -> DefaultRouter:
        providers = self.llm_providers
        router = DefaultRouter(
            RouterConfig(
                primary_provider=providers[0].name if providers else "",
                fallback_providers=[p.name for p in providers[1:]],
                local_preference=False,
            )
        )
        for provider in providers:
            router.register_provider(provider)
        return router


def _capabilities(model: ModelConfig) -> Capabilities:
    return Capabilities(
        supports_tools=model.tools,
        supports_streaming=True,
        context_window=model.context_window,
        max_input_tokens=model.max_input_tokens,
    )


def build_providers(
    config: JarvisConfig | None = None,
    secrets: SecretStore | None = None,
    on_event: EventCallback | None = None,
) -> ProviderSet:
    config = config or load_config()
    secrets = secrets or get_secret_store()
    result = ProviderSet(config=config, secrets=secrets)
    for name in CLOUD_PROVIDERS:
        result.pools[name] = KeyPool(name.upper(), secrets.keys(name.upper()), on_event=on_event)
    _build_chain(result)
    return result


def _build_chain(result: ProviderSet) -> None:
    config = result.config
    result.chain = []
    max_out = config.max_output_tokens
    for model in config.chain_models():
        ref = model.ref
        section = config.provider(model.provider)
        if not config.provider_enabled(model.provider):
            result.chain.append(ChainEntry(ref, None, "disabled", "provider disabled in config"))
            continue
        if not model.free and not config.allow_paid:
            result.chain.append(ChainEntry(ref, None, "blocked_paid", "paid model blocked by policy"))
            continue
        try:
            provider: LLMProvider
            if model.provider == "ollama":
                provider = OllamaProvider(
                    model=model.model,
                    base_url=str(section.get("base_url", "http://127.0.0.1:11434")),
                    timeout=float(section.get("timeout", 900)),
                    supports_tools=model.tools,
                    num_ctx=model.context_window or 4096,
                )
                provider.capabilities = _capabilities(model)
                result.chain.append(ChainEntry(ref, provider, "ready", "local"))
                continue
            pool = result.pools[model.provider]
            if not pool.has_keys:
                result.chain.append(
                    ChainEntry(
                        ref, None, "no_keys",
                        f"no {model.provider.upper()}_API_KEY_N in secrets.env",
                    )
                )
                continue
            if model.provider == "openrouter":
                provider = OpenRouterProvider(
                    model=model.model,
                    key_pool=pool,
                    base_url=str(section.get("base_url", "https://openrouter.ai/api/v1")),
                    capabilities=_capabilities(model),
                    timeout=float(section.get("timeout", 90)),
                    referer=str(section.get("referer", "")),
                    title=str(section.get("title", "")),
                    allow_paid=config.allow_paid,
                    max_output_tokens=max_out,
                )
            else:
                provider = OpenAICompatibleProvider(
                    provider_id=model.provider,
                    model=model.model,
                    base_url=str(section["base_url"]),
                    key_pool=pool.scoped(model.model, own_limits=bool(section.get("limits_per_model"))),
                    extra_body=model.extra,
                    capabilities=_capabilities(model),
                    timeout=float(section.get("timeout", 60)),
                    max_output_tokens=max_out,
                )
            result.chain.append(ChainEntry(ref, provider, "ready", f"{len(pool)} key(s)"))
        except PaidEndpointBlocked as exc:
            result.chain.append(ChainEntry(ref, None, "blocked_paid", str(exc)))
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning("Cannot build %s: %s", ref, exc)
            result.chain.append(ChainEntry(ref, None, "error", str(exc)[:200]))
    logger.info(
        "LLM chain: %s",
        ", ".join(f"{e.ref}={e.status}" for e in result.chain),
    )
