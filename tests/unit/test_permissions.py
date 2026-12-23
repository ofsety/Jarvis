"""Unit tests for the permission system."""
from __future__ import annotations


from assistant.tools.base import Tool, ToolPermission, ToolResult
from assistant.tools.permissions import (
    PermissionManager,
    PermissionPolicy,
    PermissionRequest,
)


class SafeTool(Tool):
    name = "safe_tool"
    permission = ToolPermission.SAFE
    parameters = {"type": "object", "properties": {}, "required": []}

    def execute(self, **kwargs) -> ToolResult:
        return ToolResult.success(data="safe", tool_name=self.name)


class LowTool(Tool):
    name = "low_tool"
    permission = ToolPermission.LOW
    parameters = {"type": "object", "properties": {}, "required": []}

    def execute(self, **kwargs) -> ToolResult:
        return ToolResult.success(data="low", tool_name=self.name)


class MediumTool(Tool):
    name = "medium_tool"
    permission = ToolPermission.MEDIUM
    parameters = {"type": "object", "properties": {}, "required": []}

    def execute(self, **kwargs) -> ToolResult:
        return ToolResult.success(data="medium", tool_name=self.name)


class HighTool(Tool):
    name = "high_tool"
    permission = ToolPermission.HIGH
    parameters = {"type": "object", "properties": {}, "required": []}

    def execute(self, **kwargs) -> ToolResult:
        return ToolResult.success(data="high", tool_name=self.name)


class TestPermissionRequest:
    def test_creation(self) -> None:
        req = PermissionRequest(
            tool_name="test",
            permission=ToolPermission.MEDIUM,
            arguments={"key": "value"},
            description="Test tool",
        )
        assert req.tool_name == "test"
        assert req.confirmed is None

    def test_confirm(self) -> None:
        req = PermissionRequest(
            tool_name="test",
            permission=ToolPermission.MEDIUM,
            arguments={},
            description="",
        )
        req.confirm()
        assert req.confirmed is True

    def test_deny(self) -> None:
        req = PermissionRequest(
            tool_name="test",
            permission=ToolPermission.MEDIUM,
            arguments={},
            description="",
        )
        req.deny()
        assert req.confirmed is False


class TestPermissionPolicy:
    def test_defaults(self) -> None:
        policy = PermissionPolicy()
        assert policy.safe_auto_execute is True
        assert policy.low_auto_execute is True
        assert policy.medium_require_confirmation is True
        assert policy.high_require_confirmation is True


class TestPermissionManager:
    def test_safe_tool_auto_executes(self) -> None:
        manager = PermissionManager()
        tool = SafeTool()
        can_execute, request = manager.check_permission(tool)
        assert can_execute is True
        assert request is None

    def test_low_tool_auto_executes(self) -> None:
        manager = PermissionManager()
        tool = LowTool()
        can_execute, request = manager.check_permission(tool)
        assert can_execute is True
        assert request is None


    def test_process_confirmation_with_callback(self) -> None:
        def always_approve(req: PermissionRequest) -> bool:
            return True

        manager = PermissionManager(confirmation_callback=always_approve)
        tool = MediumTool()
        _, request = manager.check_permission(tool)

        approved = manager.process_confirmation(request)
        assert approved is True

    def test_process_confirmation_denying_callback(self) -> None:
        def always_deny(req: PermissionRequest) -> bool:
            return False

        manager = PermissionManager(confirmation_callback=always_deny)
        tool = MediumTool()
        _, request = manager.check_permission(tool)

        approved = manager.process_confirmation(request)
        assert approved is False

    def test_process_medium_without_callback_denies(self) -> None:
        """Without a UI nobody can confirm, so MEDIUM must not run silently."""
        manager = PermissionManager()
        tool = MediumTool()
        _, request = manager.check_permission(tool)

        approved = manager.process_confirmation(request)
        assert approved is False

    def test_process_medium_headless_opt_in(self) -> None:
        manager = PermissionManager(PermissionPolicy(medium_auto_without_ui=True))
        _, request = manager.check_permission(MediumTool())
        assert manager.process_confirmation(request) is True

    def test_request_carries_real_arguments(self) -> None:
        manager = PermissionManager()
        _, request = manager.check_permission(MediumTool(), {"path": "C:/x.txt"})
        assert request.arguments == {"path": "C:/x.txt"}

    def test_process_high_without_callback_denies(self) -> None:
        manager = PermissionManager()
        tool = HighTool()
        _, request = manager.check_permission(tool)

        approved = manager.process_confirmation(request)
        assert approved is False

    def test_request_permission(self) -> None:
        manager = PermissionManager()
        tool = MediumTool()

        request = manager.request_permission(tool, {"arg": "value"})
        assert request.tool_name == "medium_tool"
        assert request.arguments == {"arg": "value"}
        assert request in manager.get_pending_requests()

    def test_get_history(self) -> None:
        manager = PermissionManager()
        tool = MediumTool()
        _, request = manager.check_permission(tool)
        manager.confirm(request)

        history = manager.get_history()
        assert len(history) == 1

    def test_clear_pending(self) -> None:
        manager = PermissionManager()
        tool = MediumTool()
        manager.check_permission(tool)
        assert len(manager) == 1

        manager.clear_pending()
        assert len(manager) == 0

    def test_custom_policy(self) -> None:
        policy = PermissionPolicy(safe_auto_execute=False)
        manager = PermissionManager(policy=policy)
        tool = SafeTool()

        can_execute, request = manager.check_permission(tool)
        assert can_execute is False

    def test_medium_tool_requires_confirmation(self) -> None:
        manager = PermissionManager()
        tool = MediumTool()
        can_execute, request = manager.check_permission(tool)
        assert can_execute is False
        assert request is not None

    def test_high_tool_requires_confirmation(self) -> None:
        manager = PermissionManager()
        tool = HighTool()
        can_execute, request = manager.check_permission(tool)
        assert can_execute is False
        assert request is not None

    def test_confirm_request(self) -> None:
        manager = PermissionManager()
        tool = MediumTool()
        _, request = manager.check_permission(tool)
        manager.confirm(request)
        assert request.confirmed is True
        assert request not in manager.get_pending_requests()

    def test_deny_request(self) -> None:
        manager = PermissionManager()
        tool = HighTool()
        _, request = manager.check_permission(tool)
        manager.deny(request)
        assert request.confirmed is False