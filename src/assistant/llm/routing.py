"""Enhanced LLM routing with privacy pre-router and budget management."""
from __future__ import annotations

import logging
import re
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Sequence

from assistant.llm.base import LLMProvider, Message
from assistant.llm.router import RouterConfig, DefaultRouter

logger = logging.getLogger(__name__)


class PrivacyLevel(Enum):
    """Privacy levels for message content."""
    PUBLIC = "public"
    INTERNAL = "internal"
    SENSITIVE = "sensitive"


@dataclass
class BudgetConfig:
    """Configuration for budget management."""
    daily_limit_usd: float | None = None
    monthly_limit_usd: float | None = None
    per_request_limit_usd: float | None = None


@dataclass
class RoutingConfig:
    """Extended configuration for hybrid routing."""
    privacy_patterns: list[str] = field(default_factory=lambda: [
        r"password", r"secret", r"api[_\s]?key", r"token",
        r"credential", r"ssn", r"credit.card",
    ])
    local_keywords: list[str] = field(default_factory=lambda: [
        "private", "personal", "confidential",
    ])
    budget: BudgetConfig = field(default_factory=BudgetConfig)
    max_retries: int = 3
    fallback_on_error: bool = True


@dataclass
class UsageRecord:
    """Record of a single LLM usage."""
    provider_name: str
    input_tokens: int
    output_tokens: int
    cost_usd: float
    timestamp: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    success: bool = True


class BudgetManager:
    """Manages budget tracking and limits."""

    def __init__(self, config: BudgetConfig) -> None:
        self._config = config
        self._usage_history: list[UsageRecord] = []
        self._lock = threading.Lock()

    def record_usage(self, record: UsageRecord) -> None:
        with self._lock:
            self._usage_history.append(record)

    def get_daily_usage(self) -> float:
        date_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        with self._lock:
            return sum(
                r.cost_usd for r in self._usage_history
                if r.timestamp.strftime("%Y-%m-%d") == date_str and r.success
            )

    def get_monthly_usage(self) -> float:
        month_str = datetime.now(timezone.utc).strftime("%Y-%m")
        with self._lock:
            return sum(
                r.cost_usd for r in self._usage_history
                if r.timestamp.strftime("%Y-%m") == month_str and r.success
            )

    def check_budget(self, estimated_cost: float = 0.0) -> tuple[bool, str]:
        if self._config.per_request_limit_usd and estimated_cost > self._config.per_request_limit_usd:
            return False, "Exceeds per-request limit"
        if self._config.daily_limit_usd:
            daily = self.get_daily_usage()
            if daily + estimated_cost > self._config.daily_limit_usd:
                return False, "Daily budget exceeded"
        if self._config.monthly_limit_usd:
            monthly = self.get_monthly_usage()
            if monthly + estimated_cost > self._config.monthly_limit_usd:
                return False, "Monthly budget exceeded"
        return True, ""

    def get_stats(self) -> dict[str, Any]:
        return {
            "daily_usage": self.get_daily_usage(),
            "monthly_usage": self.get_monthly_usage(),
            "total_requests": len([r for r in self._usage_history if r.success]),
        }


class PrivacyRouter:
    """Analyzes messages and determines privacy level."""

    def __init__(self, config: RoutingConfig | None = None) -> None:
        self._config = config or RoutingConfig()
        self._sensitive_patterns = [
            re.compile(p, re.IGNORECASE) for p in self._config.privacy_patterns
        ]

    def analyze(self, messages: Sequence[Message]) -> PrivacyLevel:
        for msg in messages:
            content = msg.content.lower()
            for pattern in self._sensitive_patterns:
                if pattern.search(content):
                    return PrivacyLevel.SENSITIVE
            for keyword in self._config.local_keywords:
                if keyword in content:
                    return PrivacyLevel.INTERNAL
        return PrivacyLevel.PUBLIC

    def should_use_local(self, messages: Sequence[Message]) -> bool:
        level = self.analyze(messages)
        return level in (PrivacyLevel.SENSITIVE, PrivacyLevel.INTERNAL)


class HybridRouter(DefaultRouter):
    """Enhanced router with privacy, budget, and fallback support."""

    def __init__(
        self,
        config: RouterConfig | None = None,
        routing_config: RoutingConfig | None = None,
        budget_manager: BudgetManager | None = None,
    ) -> None:
        super().__init__(config)
        self._routing_config = routing_config or RoutingConfig()
        self._privacy_router = PrivacyRouter(self._routing_config)
        self._budget_manager = budget_manager or BudgetManager(self._routing_config.budget)
        self._usage_records: list[UsageRecord] = []

    @property
    def budget_manager(self) -> BudgetManager:
        return self._budget_manager

    @property
    def privacy_router(self) -> PrivacyRouter:
        return self._privacy_router

    def select_provider(
        self,
        messages: Sequence[Message],
        *,
        requires_tools: bool = False,
    ) -> LLMProvider:
        if not self._providers:
            raise RuntimeError("No LLM providers registered")

        if self._privacy_router.should_use_local(messages):
            local = self._find_local_provider(requires_tools)
            if local:
                return local

        provider = self._try_priority_chain(requires_tools)
        if provider:
            return provider

        for p in self._providers.values():
            if self._is_suitable(p, requires_tools):
                return p
        return next(iter(self._providers.values()))

    def _find_local_provider(self, requires_tools: bool) -> LLMProvider | None:
        for provider in self._providers.values():
            if provider.name.startswith("ollama:") and self._is_suitable(provider, requires_tools):
                return provider
        return None

    def _try_priority_chain(self, requires_tools: bool) -> LLMProvider | None:
        priority: list[str] = []
        if self._config.primary_provider:
            priority.append(self._config.primary_provider)
        priority.extend(self._config.fallback_providers)
        for name in priority:
            provider = self._providers.get(name)
            if provider and self._is_suitable(provider, requires_tools):
                return provider
        return None

    def record_usage(self, provider_name: str, input_tokens: int, output_tokens: int, cost_usd: float, success: bool = True) -> None:
        record = UsageRecord(
            provider_name=provider_name,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cost_usd=cost_usd,
            success=success,
        )
        self._usage_records.append(record)
        self._budget_manager.record_usage(record)

    def get_provider_stats(self) -> dict[str, Any]:
        stats: dict[str, dict[str, Any]] = {}
        for record in self._usage_records:
            if record.provider_name not in stats:
                stats[record.provider_name] = {"requests": 0, "tokens_in": 0, "tokens_out": 0, "cost": 0.0}
            s = stats[record.provider_name]
            s["requests"] += 1
            s["tokens_in"] += record.input_tokens
            s["tokens_out"] += record.output_tokens
            s["cost"] += record.cost_usd
        return stats


def create_hybrid_router(
    providers: Sequence[LLMProvider],
    primary: str = "",
    fallbacks: Sequence[str] = (),
    routing_config: RoutingConfig | None = None,
) -> HybridRouter:
    config = RouterConfig(primary_provider=primary, fallback_providers=list(fallbacks))
    router = HybridRouter(config=config, routing_config=routing_config)
    for provider in providers:
        router.register_provider(provider)
    return router