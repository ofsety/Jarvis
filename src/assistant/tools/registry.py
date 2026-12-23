"""Tool registry: central registration and discovery of tools.

Provides a registry where tools can be registered, discovered, and
retrieved by name. The registry also provides tool specs formatted
for LLM consumption.
"""
from __future__ import annotations

import logging
import re
import threading
from typing import Any

from assistant.i18n import tr
from assistant.tools.base import Tool, ToolResult, ToolStatus
from assistant.tools.permissions import PermissionManager, PermissionRequest

logger = logging.getLogger(__name__)

#: Function names accepted by chat/completions providers (Groq, NVIDIA, OpenRouter).
TOOL_NAME_RE = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")


class ToolRegistry:
    """Central registry for tool discovery and execution.

    Tools register themselves with the registry, which then provides
    discovery, validation, and execution services to the agent.
    """

    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}

    def register(self, tool: Tool) -> None:
        """Register a tool in the registry.

        Args:
            tool: Tool instance to register

        Raises:
            ValueError: If a tool with the same name is already registered
        """
        if not tool.name:
            raise ValueError("Tool must have a non-empty name")
        if not TOOL_NAME_RE.match(tool.name):
            raise ValueError(
                f"Tool name '{tool.name}' is not API-compatible (letters, digits, _ and - only)"
            )

        if tool.name in self._tools:
            logger.warning("Tool '%s' is already registered, overwriting", tool.name)

        self._tools[tool.name] = tool
        logger.info("Registered tool: %s", tool.name)

    def unregister(self, name: str) -> bool:
        """Remove a tool from the registry.

        Args:
            name: Name of the tool to remove

        Returns:
            True if the tool was removed, False if not found
        """
        if name in self._tools:
            del self._tools[name]
            logger.info("Unregistered tool: %s", name)
            return True
        return False

    def register_alias(self, alias: str, tool: Tool) -> None:
        """Register an additional name pointing at an existing tool instance."""
        if not alias or not TOOL_NAME_RE.match(alias):
            raise ValueError(f"Alias '{alias}' must be non-empty and API-compatible")
        self._tools[alias] = tool
        logger.info("Registered alias '%s' -> '%s'", alias, tool.name)

    def register_many(self, tool: Tool, *aliases: str) -> None:
        """Register a tool under its own name plus any aliases."""
        self.register(tool)
        for alias in aliases:
            self.register_alias(alias, tool)

    def get(self, name: str) -> Tool | None:
        """Get a tool by name.

        Args:
            name: Tool name to look up

        Returns:
            Tool instance or None if not found
        """
        return self._tools.get(name)

    def list_names(self) -> list[str]:
        """List all registered tool names."""
        return list(self._tools.keys())

    def list_tools(self) -> list[Tool]:
        """List all registered tool instances."""
        return list(self._tools.values())

    def get_specs(self, context: str | None = None, extra: set[str] | None = None) -> list[dict[str, Any]]:
        """Get tool specs formatted for LLM tool descriptions.

        Args:
            context: recent conversation text. When given, only "core" tools
                and the groups the text is about are returned
                (see tools/selection.py); None returns every tool.
            extra: groups to add whatever the context says.

        Returns:
            List of dicts with name, description, and parameters
        """
        groups: set[str] | None = None
        if context is not None:
            from assistant.tools.selection import select_groups, with_implied

            groups = select_groups(context) | with_implied(set(extra or ()))
        # Aliases point at the same instance: advertise each tool once, under
        # its own name, so the model does not pay tokens for duplicates.
        seen: set[int] = set()
        specs = []
        for tool in self._tools.values():
            if id(tool) in seen:
                continue
            seen.add(id(tool))
            group = getattr(tool, "group", "core")
            if groups is not None and group != "core" and group not in groups:
                continue
            specs.append(tool.to_spec())
        return specs

    def execute(self, name: str, **kwargs: Any) -> Any:
        """Execute a tool by name with given arguments.

        Args:
            name: Tool name
            **kwargs: Arguments to pass to the tool

        Returns:
            ToolResult from execution

        Raises:
            KeyError: If tool is not found
        """
        tool = self._tools.get(name)
        if tool is None:
            raise KeyError(f"Tool '{name}' not found in registry")

        # Validate arguments
        is_valid, error = tool.validate(**kwargs)
        if not is_valid:
            return ToolResult(
                status=ToolStatus.ERROR,
                error=error,
                tool_name=name,
            )

        return tool.execute(**kwargs)

    async def execute_async(self, name: str, **kwargs: Any) -> ToolResult:
        """Asynchronously execute a tool by name."""
        tool = self._tools.get(name)
        if tool is None:
            return ToolResult(status=ToolStatus.ERROR, error=f"Tool '{name}' not found", tool_name=name)
        is_valid, error = tool.validate(**kwargs)
        if not is_valid:
            return ToolResult(status=ToolStatus.ERROR, error=error, tool_name=name)
        return await tool.execute_async(**kwargs)

    def execute_with_permission(
        self,
        name: str,
        permission_manager: PermissionManager,
        cancel_event: threading.Event | None = None,
        force_confirmation: bool = False,
        arguments: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> tuple[ToolResult, PermissionRequest | None]:
        """Execute a tool with permission checking and timeout support.

        Args:
            name: Tool name
            permission_manager: PermissionManager for checking permissions
            cancel_event: Optional cancellation event
            **kwargs: Arguments to pass to the tool

        Returns:
            Tuple of (ToolResult, PermissionRequest or None)
        """
        # Tool arguments may themselves be called "name" (app_open, contact_find):
        # the agent passes them as a dict so they never collide with ours.
        if arguments is not None:
            kwargs = {**arguments, **kwargs}
        tool = self._tools.get(name)
        if tool is None:
            return ToolResult(
                status=ToolStatus.ERROR,
                error=f"Tool '{name}' not found",
                tool_name=name,
            ), None

        # Validate arguments
        is_valid, error = tool.validate(**kwargs)
        if not is_valid:
            return ToolResult(
                status=ToolStatus.ERROR,
                error=error,
                tool_name=name,
            ), None

        blocked = tool.blocked_reason(kwargs) if hasattr(tool, "blocked_reason") else None
        if blocked:
            return ToolResult(
                status=ToolStatus.PERMISSION_DENIED,
                error=tr("Не выполнено: {0}", blocked),
                tool_name=name,
            ), None

        # Check permission (with the real arguments, so the user sees them)
        can_execute, request = permission_manager.check_permission(tool, kwargs)
        if can_execute and force_confirmation:
            can_execute, request = False, permission_manager.request_permission(tool, kwargs)
        if not can_execute:
            if request is None:
                return ToolResult(
                    status=ToolStatus.PERMISSION_DENIED,
                    error=f"Permission denied for tool '{name}'",
                    tool_name=name,
                ), None
            # Process the confirmation request
            had_ui = bool(getattr(permission_manager, "has_ui", False))
            approved = permission_manager.process_confirmation(request)
            if not approved:
                why = (tr("Пользователь отклонил это действие в окне подтверждения. Не повторяй его, "
                          "пока пользователь сам не попросит снова.") if had_ui else
                       tr("Действие требует подтверждения пользователя, но окна подтверждения нет "
                          "(запуск без интерфейса), поэтому оно не выполнено."))
                return ToolResult(
                    status=ToolStatus.PERMISSION_DENIED,
                    error=f"Permission denied for tool '{name}': {why}",
                    tool_name=name,
                ), request

        if cancel_event is not None and cancel_event.is_set():  # «Стоп» while the question was open
            return ToolResult(status=ToolStatus.CANCELLED, error=tr("Остановлено до начала действия"),
                              tool_name=name), request

        # Execute with timeout
        result = tool.execute_with_timeout(
            cancel_event=cancel_event,
            **kwargs,
        )
        return result, None

    def __contains__(self, name: str) -> bool:
        return name in self._tools

    def __len__(self) -> int:
        return len(self._tools)

    def __repr__(self) -> str:
        names = ", ".join(self._tools.keys()) or "empty"
        return f"<ToolRegistry: {names}>"


# Default global registry instance
_default_registry: ToolRegistry | None = None


def get_default_registry() -> ToolRegistry:
    """Get or create the default global tool registry."""
    global _default_registry
    if _default_registry is None:
        _default_registry = ToolRegistry()
    return _default_registry


def reset_default_registry() -> None:
    """Reset the default registry (useful for testing)."""
    global _default_registry
    _default_registry = None