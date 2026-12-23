"""Unit tests for the tool protocol."""
from __future__ import annotations

from assistant.tools.base import (
    Tool,
    ToolResult,
    ToolStatus,
    ToolPermission,
)


class TestToolStatus:
    """Tests for ToolStatus enum."""

    def test_status_values(self) -> None:
        assert ToolStatus.SUCCESS.value == "success"
        assert ToolStatus.ERROR.value == "error"
        assert ToolStatus.CANCELLED.value == "cancelled"
        assert ToolStatus.TIMEOUT.value == "timeout"
        assert ToolStatus.PERMISSION_DENIED.value == "permission_denied"


class TestToolPermission:
    """Tests for ToolPermission enum."""

    def test_permission_values(self) -> None:
        assert ToolPermission.SAFE.value == "safe"
        assert ToolPermission.LOW.value == "low"
        assert ToolPermission.MEDIUM.value == "medium"
        assert ToolPermission.HIGH.value == "high"


class TestToolResult:
    """Tests for ToolResult dataclass."""

    def test_success_result(self) -> None:
        result = ToolResult.success(data={"key": "value"}, tool_name="test")
        assert result.is_success is True
        assert result.status == ToolStatus.SUCCESS
        assert result.data == {"key": "value"}
        assert result.error is None
        assert result.tool_name == "test"

    def test_failure_result(self) -> None:
        result = ToolResult.failure("Something went wrong", tool_name="test")
        assert result.is_success is False
        assert result.status == ToolStatus.ERROR
        assert result.data is None
        assert result.error == "Something went wrong"
        assert result.tool_name == "test"

    def test_default_values(self) -> None:
        result = ToolResult(status=ToolStatus.SUCCESS)
        assert result.data is None
        assert result.error is None
        assert result.tool_name == ""


class TestToolValidation:
    """Tests for Tool argument validation."""

    def test_validate_required_fields(self) -> None:
        class TestTool(Tool):
            name = "test"
            parameters = {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "count": {"type": "integer"},
                },
                "required": ["name"],
            }

            def execute(self, **kwargs):
                return ToolResult.success()

        tool = TestTool()

        # Valid: required field present
        is_valid, error = tool.validate(name="test")
        assert is_valid is True
        assert error is None

        # Invalid: missing required field
        is_valid, error = tool.validate(count=5)
        assert is_valid is False
        assert "Missing required argument: name" in error

    def test_validate_type_checking(self) -> None:
        class TestTool(Tool):
            name = "test"
            parameters = {
                "type": "object",
                "properties": {
                    "count": {"type": "integer"},
                },
                "required": [],
            }

            def execute(self, **kwargs):
                return ToolResult.success()

        tool = TestTool()

        # Valid type
        is_valid, error = tool.validate(count=5)
        assert is_valid is True

        # Invalid type
        is_valid, error = tool.validate(count="not_a_number")
        assert is_valid is False
        assert "expected type" in error

    def test_to_spec(self) -> None:
        class TestTool(Tool):
            name = "my_tool"
            description = "A test tool"
            parameters = {"type": "object"}

            def execute(self, **kwargs):
                return ToolResult.success()

        tool = TestTool()
        spec = tool.to_spec()
        assert spec == {
            "name": "my_tool",
            "description": "A test tool",
            "parameters": {"type": "object"},
        }