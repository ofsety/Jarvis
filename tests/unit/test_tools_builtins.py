"""Unit tests for built-in tools."""
from __future__ import annotations


from assistant.tools.base import ToolStatus
from assistant.tools.builtins import (
    TimeTool,
    CalculatorTool,
    IdentityTool,
    register_builtins,
)
from assistant.tools.registry import ToolRegistry


class TestTimeTool:
    """Tests for TimeTool."""

    def test_execute_returns_time(self) -> None:
        tool = TimeTool()
        result = tool.execute()
        assert result.is_success is True
        assert result.status == ToolStatus.SUCCESS
        assert "utc" in result.data
        assert "local" in result.data

    def test_execute_with_format(self) -> None:
        tool = TimeTool()
        result = tool.execute(format="%Y-%m-%d")
        assert result.is_success is True
        # Should be a date string like "2024-01-15"
        assert len(result.data["utc"]) == 10

    def test_permission_is_safe(self) -> None:
        tool = TimeTool()
        assert tool.permission.value == "safe"

    def test_spec(self) -> None:
        tool = TimeTool()
        spec = tool.to_spec()
        assert spec["name"] == "get_time"
        assert "description" in spec
        assert "parameters" in spec


class TestCalculatorTool:
    """Tests for CalculatorTool."""

    def test_addition(self) -> None:
        tool = CalculatorTool()
        result = tool.execute(expression="2 + 2")
        assert result.is_success is True
        assert result.data["result"] == 4

    def test_subtraction(self) -> None:
        tool = CalculatorTool()
        result = tool.execute(expression="10 - 3")
        assert result.is_success is True
        assert result.data["result"] == 7

    def test_multiplication(self) -> None:
        tool = CalculatorTool()
        result = tool.execute(expression="3 * 4")
        assert result.is_success is True
        assert result.data["result"] == 12

    def test_division(self) -> None:
        tool = CalculatorTool()
        result = tool.execute(expression="10 / 2")
        assert result.is_success is True
        assert result.data["result"] == 5.0

    def test_division_by_zero(self) -> None:
        tool = CalculatorTool()
        result = tool.execute(expression="10 / 0")
        assert result.is_success is False
        assert "zero" in result.error.lower()

    def test_negative_numbers(self) -> None:
        tool = CalculatorTool()
        result = tool.execute(expression="-5 + 3")
        assert result.is_success is True
        assert result.data["result"] == -2

    def test_empty_expression_fails(self) -> None:
        tool = CalculatorTool()
        result = tool.execute(expression="")
        assert result.is_success is False

    def test_permission_is_safe(self) -> None:
        tool = CalculatorTool()
        assert tool.permission.value == "safe"


class TestIdentityTool:
    """Tests for IdentityTool."""

    def test_execute_returns_info(self) -> None:
        tool = IdentityTool()
        result = tool.execute()
        assert result.is_success is True
        assert "name" in result.data
        assert "version" in result.data
        assert "capabilities" in result.data

    def test_permission_is_safe(self) -> None:
        tool = IdentityTool()
        assert tool.permission.value == "safe"


class TestRegisterBuiltins:
    """Tests for register_builtins function."""

    def test_registers_all_tools(self) -> None:
        registry = ToolRegistry()
        register_builtins(registry)
        assert len(registry) == 3
        assert "get_time" in registry
        assert "calculate" in registry
        assert "assistant_info" in registry

    def test_tools_are_functional(self) -> None:
        registry = ToolRegistry()
        register_builtins(registry)

        time_result = registry.execute("get_time")
        assert time_result.is_success is True

        calc_result = registry.execute("calculate", expression="1 + 1")
        assert calc_result.is_success is True
        assert calc_result.data["result"] == 2