"""Unit tests for tool execution with timeout and cancellation."""
from __future__ import annotations

import threading
import time


from assistant.tools.base import (
    Tool,
    ToolResult,
    ToolStatus,
    ToolPermission,
)
from assistant.tools.registry import ToolRegistry


class FastTool(Tool):
    """Tool that completes quickly."""

    name = "fast_tool"
    description = "Completes immediately"
    permission = ToolPermission.SAFE
    timeout = 5.0
    parameters = {"type": "object", "properties": {}, "required": []}

    def execute(self, **kwargs) -> ToolResult:
        return ToolResult.success(data="done", tool_name=self.name)


class SlowTool(Tool):
    """Tool that takes a long time."""

    name = "slow_tool"
    description = "Takes a long time"
    permission = ToolPermission.SAFE
    timeout = 0.1  # Very short timeout for testing
    parameters = {"type": "object", "properties": {}, "required": []}

    def execute(self, **kwargs) -> ToolResult:
        time.sleep(10)  # Will be interrupted by timeout
        return ToolResult.success(data="should not reach", tool_name=self.name)


class TestToolExecuteWithTimeout:
    """Tests for Tool.execute_with_timeout."""

    def test_fast_tool_completes(self) -> None:
        tool = FastTool()
        result = tool.execute_with_timeout()
        assert result.is_success is True
        assert result.data == "done"

    def test_slow_tool_times_out(self) -> None:
        tool = SlowTool()
        result = tool.execute_with_timeout(timeout=0.1)
        assert result.status == ToolStatus.TIMEOUT
        assert "timed out" in result.error.lower()

    def test_cancellation(self) -> None:
        tool = SlowTool()
        cancel_event = threading.Event()
        cancel_event.set()  # Pre-set cancellation

        result = tool.execute_with_timeout(cancel_event=cancel_event)
        assert result.status == ToolStatus.CANCELLED

    def test_custom_timeout(self) -> None:
        tool = FastTool()
        result = tool.execute_with_timeout(timeout=10.0)
        assert result.is_success is True


class TestRegistryExecuteWithPermission:
    """Tests for ToolRegistry.execute_with_permission."""

    def test_execute_safe_tool(self) -> None:
        from assistant.tools.permissions import PermissionManager

        registry = ToolRegistry()
        registry.register(FastTool())
        manager = PermissionManager()

        result, request = registry.execute_with_permission(
            "fast_tool",
            permission_manager=manager,
        )
        assert result.is_success is True
        assert request is None

    def test_execute_with_validation_error(self) -> None:
        from assistant.tools.permissions import PermissionManager

        class RequiredArgTool(Tool):
            name = "required_arg_tool"
            parameters = {
                "type": "object",
                "properties": {"name": {"type": "string"}},
                "required": ["name"],
            }

            def execute(self, **kwargs) -> ToolResult:
                return ToolResult.success(data="ok")

        registry = ToolRegistry()
        registry.register(RequiredArgTool())
        manager = PermissionManager()

        result, request = registry.execute_with_permission(
            "required_arg_tool",
            permission_manager=manager,
        )
        assert result.is_success is False
        assert "Missing required argument" in result.error

    def test_execute_missing_tool(self) -> None:
        from assistant.tools.permissions import PermissionManager

        registry = ToolRegistry()
        manager = PermissionManager()

        result, request = registry.execute_with_permission(
            "nonexistent",
            permission_manager=manager,
        )
        assert result.is_success is False
        assert "not found" in result.error