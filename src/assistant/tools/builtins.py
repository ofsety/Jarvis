"""Built-in tools available to the agent.

These are simple tools that demonstrate the tool system and provide
basic functionality. More complex tools (filesystem, web, etc.) will
be added in their respective blocks.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone

from assistant.tools.base import (
    Tool,
    ToolResult,
    ToolPermission,
)

logger = logging.getLogger(__name__)


class TimeTool(Tool):
    """Returns the current date and time.

    This is a SAFE tool that provides the current UTC and local time.
    Useful for questions about time, dates, or scheduling.
    """

    name = "get_time"
    description = "Get the current date and time in UTC and local timezone"
    permission = ToolPermission.SAFE
    parameters = {
        "type": "object",
        "properties": {
            "format": {
                "type": "string",
                "description": "Optional strftime format string (default: ISO format)",
            }
        },
        "required": [],
    }

    def execute(self, **kwargs) -> ToolResult:
        """Execute the time tool."""
        fmt = kwargs.get("format")

        try:
            now_utc = datetime.now(timezone.utc)
            now_local = datetime.now()

            if fmt:
                utc_str = now_utc.strftime(fmt)
                local_str = now_local.strftime(fmt)
            else:
                utc_str = now_utc.isoformat()
                local_str = now_local.isoformat()

            data = {
                "utc": utc_str,
                "local": local_str,
                "timezone": str(now_local.astimezone().tzinfo),
            }
            return ToolResult.success(data=data, tool_name=self.name)

        except Exception as exc:
            logger.error("TimeTool error: %s", exc)
            return ToolResult.failure(str(exc), tool_name=self.name)


class CalculatorTool(Tool):
    """Simple calculator for basic arithmetic.

    SAFE tool that evaluates basic mathematical expressions.
    Supports addition, subtraction, multiplication, division.
    """

    name = "calculate"
    description = "Perform basic arithmetic calculations (+, -, *, /)"
    permission = ToolPermission.SAFE
    timeout = 5.0
    parameters = {
        "type": "object",
        "properties": {
            "expression": {
                "type": "string",
                "description": "Mathematical expression to evaluate, e.g. '2 + 2'",
            }
        },
        "required": ["expression"],
    }

    def execute(self, **kwargs) -> ToolResult:
        """Execute the calculator tool."""
        expression = kwargs.get("expression", "")

        if not expression:
            return ToolResult.failure(
                "Expression is required", tool_name=self.name
            )

        try:
            result = self._safe_eval(expression)
            return ToolResult.success(
                data={"expression": expression, "result": result},
                tool_name=self.name,
            )
        except ZeroDivisionError:
            return ToolResult.failure(
                "Division by zero", tool_name=self.name
            )
        except Exception as exc:
            logger.error("CalculatorTool error: %s", exc)
            return ToolResult.failure(str(exc), tool_name=self.name)

    @staticmethod
    def _safe_eval(expression: str) -> float:
        """Safely evaluate a basic arithmetic expression."""
        import ast
        import operator

        operators = {
            ast.Add: operator.add,
            ast.Sub: operator.sub,
            ast.Mult: operator.mul,
            ast.Div: operator.truediv,
            ast.USub: operator.neg,
            ast.UAdd: operator.pos,
        }

        def _eval(node):
            # ast.Num is removed in Python 3.12+; ast.Constant is the
            # replacement and also covers complex/None literals we reject
            # by type below.
            if isinstance(node, ast.Constant):
                if isinstance(node.value, bool) or not isinstance(
                    node.value, (int, float)
                ):
                    raise ValueError(f"Unsupported constant: {node.value!r}")
                return node.value
            if isinstance(node, ast.BinOp):
                op_type = type(node.op)
                if op_type not in operators:
                    raise ValueError(f"Unsupported operator: {op_type}")
                left = _eval(node.left)
                right = _eval(node.right)
                return operators[op_type](left, right)
            if isinstance(node, ast.UnaryOp):
                op_type = type(node.op)
                if op_type not in operators:
                    raise ValueError(f"Unsupported operator: {op_type}")
                operand = _eval(node.operand)
                return operators[op_type](operand)
            raise ValueError(f"Unsupported expression: {type(node)}")

        tree = ast.parse(expression, mode="eval")
        return _eval(tree.body)


class IdentityTool(Tool):
    """Returns information about the assistant.

    SAFE tool that provides basic identity and capability information.
    """

    name = "assistant_info"
    description = "Get information about the assistant's capabilities and version"
    permission = ToolPermission.SAFE
    parameters = {
        "type": "object",
        "properties": {},
        "required": [],
    }

    def execute(self, **kwargs) -> ToolResult:
        """Return assistant info."""
        try:
            from assistant import __version__
            data = {
                "name": "AI Desktop Assistant",
                "version": __version__,
                "capabilities": ["conversation", "tool_use", "file_access", "web_access"],
            }
            return ToolResult.success(data=data, tool_name=self.name)
        except Exception as exc:
            return ToolResult.failure(str(exc), tool_name=self.name)


def register_builtins(registry: Tool | None = None) -> None:
    """Register all built-in tools with the given registry.

    If no registry is provided, uses the default global registry.
    """
    from assistant.tools.registry import get_default_registry

    # NOTE: must use an explicit None check. ToolRegistry defines __len__,
    # so an empty registry is falsy and `registry or default` would silently
    # register into the global registry instead of the caller's instance.
    target = registry if registry is not None else get_default_registry()

    builtins = [TimeTool(), CalculatorTool(), IdentityTool()]
    for tool in builtins:
        target.register(tool)