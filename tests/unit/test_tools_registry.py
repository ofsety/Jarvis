"""Unit tests for the tool registry."""
from __future__ import annotations

import pytest

from assistant.tools.base import Tool, ToolResult
from assistant.tools.registry import (
    ToolRegistry,
    get_default_registry,
    reset_default_registry,
)


class DummyTool(Tool):
    """Simple tool for testing."""

    name = "dummy"
    description = "A dummy tool"
    parameters = {"type": "object", "properties": {}, "required": []}

    def execute(self, **kwargs) -> ToolResult:
        return ToolResult.success(data="dummy_result", tool_name=self.name)


class AnotherTool(Tool):
    """Another tool for testing."""

    name = "another"
    description = "Another tool"
    parameters = {
        "type": "object",
        "properties": {"value": {"type": "string"}},
        "required": ["value"],
    }

    def execute(self, **kwargs) -> ToolResult:
        value = kwargs.get("value", "")
        return ToolResult.success(data=f"got_{value}", tool_name=self.name)


@pytest.fixture
def registry() -> ToolRegistry:
    """Create a fresh registry for each test."""
    return ToolRegistry()


class TestToolRegistry:
    """Tests for ToolRegistry class."""

    def test_register_tool(self, registry: ToolRegistry) -> None:
        tool = DummyTool()
        registry.register(tool)
        assert "dummy" in registry
        assert registry.get("dummy") is tool

    def test_register_empty_name_raises(self, registry: ToolRegistry) -> None:
        tool = DummyTool()
        tool.name = ""
        with pytest.raises(ValueError, match="non-empty name"):
            registry.register(tool)

    def test_register_overwrites(self, registry: ToolRegistry) -> None:
        tool1 = DummyTool()
        tool2 = DummyTool()
        registry.register(tool1)
        registry.register(tool2)
        assert registry.get("dummy") is tool2

    def test_unregister(self, registry: ToolRegistry) -> None:
        registry.register(DummyTool())
        assert registry.unregister("dummy") is True
        assert "dummy" not in registry

    def test_unregister_missing(self, registry: ToolRegistry) -> None:
        assert registry.unregister("nonexistent") is False

    def test_get_missing(self, registry: ToolRegistry) -> None:
        assert registry.get("nonexistent") is None

    def test_list_names(self, registry: ToolRegistry) -> None:
        registry.register(DummyTool())
        registry.register(AnotherTool())
        names = registry.list_names()
        assert "dummy" in names
        assert "another" in names

    def test_list_tools(self, registry: ToolRegistry) -> None:
        tool = DummyTool()
        registry.register(tool)
        tools = registry.list_tools()
        assert tool in tools

    def test_get_specs(self, registry: ToolRegistry) -> None:
        registry.register(DummyTool())
        specs = registry.get_specs()
        assert len(specs) == 1
        assert specs[0]["name"] == "dummy"
        assert specs[0]["description"] == "A dummy tool"

    def test_execute_success(self, registry: ToolRegistry) -> None:
        registry.register(DummyTool())
        result = registry.execute("dummy")
        assert result.is_success is True
        assert result.data == "dummy_result"

    def test_execute_with_args(self, registry: ToolRegistry) -> None:
        registry.register(AnotherTool())
        result = registry.execute("another", value="test")
        assert result.is_success is True
        assert result.data == "got_test"

    def test_execute_missing_tool(self, registry: ToolRegistry) -> None:
        with pytest.raises(KeyError, match="not found"):
            registry.execute("nonexistent")

    def test_execute_validation_failure(self, registry: ToolRegistry) -> None:
        registry.register(AnotherTool())
        result = registry.execute("another")  # Missing required "value"
        assert result.is_success is False
        assert "Missing required argument" in result.error

    def test_len(self, registry: ToolRegistry) -> None:
        assert len(registry) == 0
        registry.register(DummyTool())
        assert len(registry) == 1

    def test_contains(self, registry: ToolRegistry) -> None:
        registry.register(DummyTool())
        assert "dummy" in registry
        assert "missing" not in registry


class TestDefaultRegistry:
    """Tests for the default global registry."""

    def setup_method(self) -> None:
        reset_default_registry()

    def teardown_method(self) -> None:
        reset_default_registry()

    def test_get_default_creates_new(self) -> None:
        registry = get_default_registry()
        assert isinstance(registry, ToolRegistry)

    def test_get_default_returns_same(self) -> None:
        reg1 = get_default_registry()
        reg2 = get_default_registry()
        assert reg1 is reg2

    def test_reset_creates_new(self) -> None:
        reg1 = get_default_registry()
        reset_default_registry()
        reg2 = get_default_registry()
        assert reg1 is not reg2