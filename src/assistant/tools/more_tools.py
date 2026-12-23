"""``more_tools``: the model asks for a tool group that was not offered.

Only the groups the conversation is about are sent with a request
(tools/selection.py). When the words of the request did not reveal the topic,
the model turns the group on itself instead of answering «я этого не умею».
"""
from __future__ import annotations

from typing import Any

from assistant.i18n import tr
from assistant.tools.base import Tool, ToolPermission, ToolResult
from assistant.tools.selection import GROUP_ABOUT


class MoreToolsTool(Tool):
    name = "more_tools"
    permission = ToolPermission.SAFE
    has_side_effects = False
    timeout = 5.0

    def __init__(self, registry: Any) -> None:
        self._registry = registry
        #: Groups turned on for the current request (cleared by the agent).
        self.enabled: set[str] = set()

    def _groups(self) -> dict[str, str]:
        present = {getattr(t, "group", "core") for t in self._registry.list_tools()}
        return {g: about for g, about in GROUP_ABOUT.items() if g in present}

    @property
    def description(self) -> str:  # type: ignore[override]
        listing = "; ".join(f"{g} — {tr(about)}" for g, about in self._groups().items())
        return (tr("Подключить инструменты, которых сейчас нет в списке. Вызови это, прежде чем "
                   "сказать, что чего-то не умеешь. Группы: {0}.",
                   listing))

    @property
    def parameters(self) -> dict[str, Any]:  # type: ignore[override]
        return {"type": "object", "properties": {
            "groups": {"type": "array", "items": {"type": "string", "enum": list(self._groups())}}},
            "required": ["groups"]}

    def execute(self, **kwargs: Any) -> ToolResult:
        wanted = kwargs.get("groups") or []
        wanted = {str(g) for g in ([wanted] if isinstance(wanted, str) else wanted)}
        known = wanted & set(self._groups())
        if not known:
            return ToolResult.failure(tr("Нет таких групп. Есть: {0}", ', '.join(self._groups())), tool_name=self.name)
        self.enabled |= known
        names = sorted({t.name for t in self._registry.list_tools() if getattr(t, "group", "core") in known})
        return ToolResult.success({"enabled": sorted(known), "tools": names,
                                   "note": tr("Инструменты подключены, вызывай нужный.")}, tool_name=self.name)
