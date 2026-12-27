"""Tool protocol: base classes and types for the tool system.

Implements the tool abstraction described in ARCHITECTURE.md section 15.
All tools must inherit from :class:`Tool` and implement the execute method.
"""
from __future__ import annotations

import logging
import queue
import threading
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import Enum
from typing import Any, Callable

from assistant.i18n import tr, tr_tree

logger = logging.getLogger(__name__)

_running = threading.local()


def running_cancel_event() -> threading.Event | None:
    """The «Стоп» event of the tool running on this thread (None outside a tool)."""
    return getattr(_running, "cancel_event", None)


def on_caller_thread(fn: Callable[[], Any]) -> Any:
    """Run ``fn`` on the thread that started the current tool and return its result.

    A question to the user in the middle of a tool needs it: a voice
    conversation can only be continued by its own thread."""
    calls: queue.Queue[Any] | None = getattr(_running, "calls", None)
    if calls is None:
        return fn()
    box: dict[str, Any] = {}
    done = threading.Event()
    calls.put((fn, box, done))
    done.wait()
    if "error" in box:
        raise box["error"]
    return box["value"]


def _serve(calls: "queue.Queue[Any]") -> float:
    """Run what the tool asked for; returns the seconds it took."""
    started = time.monotonic()
    while True:
        try:
            fn, box, done = calls.get_nowait()
        except queue.Empty:
            return time.monotonic() - started
        try:
            box["value"] = fn()
        except Exception as exc:
            box["error"] = exc
        finally:
            done.set()


class ToolStatus(Enum):
    """Status codes for tool execution results."""
    SUCCESS = "success"
    ERROR = "error"
    CANCELLED = "cancelled"
    TIMEOUT = "timeout"
    PERMISSION_DENIED = "permission_denied"


class ToolPermission(Enum):
    """Risk levels for tools (ARCHITECTURE.md section 16)."""
    SAFE = "safe"
    READ_ONLY = "safe"          # alias of SAFE
    LOW = "low"
    SAFE_ACTION = "low"         # alias of LOW
    MEDIUM = "medium"
    CONFIRM_REQUIRED = "medium"  # alias of MEDIUM
    HIGH = "high"
    RESTRICTED = "restricted"   # disabled unless explicitly enabled


@dataclass(frozen=True)
class ToolResult:
    """Structured result from tool execution.

    Attributes:
        status: Execution status (success, error, etc.)
        data: Result data on success
        error: Error message on failure
        tool_name: Name of the tool that produced this result
    """
    status: ToolStatus
    data: Any = None
    error: str | None = None
    tool_name: str = ""
    execution_time: float = 0.0

    @property
    def result(self) -> Any:
        """Alias for ``data`` (standardized result field name)."""
        return self.data

    @property
    def is_success(self) -> bool:
        """Check if the tool execution was successful."""
        return self.status == ToolStatus.SUCCESS

    @classmethod
    def success(cls, data: Any = None, tool_name: str = "", execution_time: float = 0.0) -> ToolResult:
        """Create a successful result."""
        return cls(status=ToolStatus.SUCCESS, data=data, tool_name=tool_name, execution_time=execution_time)

    @classmethod
    def failure(cls, error: str, tool_name: str = "", execution_time: float = 0.0) -> ToolResult:
        """Create a failure result."""
        return cls(status=ToolStatus.ERROR, error=error, tool_name=tool_name, execution_time=execution_time)


class Tool(ABC):
    """Abstract base class for all tools.

    Tools are the controlled interface through which the LLM can interact
    with the system. Each tool has a name, description, parameter schema,
    and permission level.

    Subclasses must implement:
        - execute: Run the tool with given arguments
    """

    name: str = ""
    description: str = ""
    parameters: dict[str, Any] = {}
    permission: ToolPermission = ToolPermission.SAFE
    timeout: float = 30.0  # Default timeout in seconds
    #: Tool group for relevance-based selection (tools/selection.py);
    #: "core" tools are always offered to the model.
    group: str = "core"
    #: Explicit override; None means "anything above SAFE changes state".
    has_side_effects: bool | None = None

    @property
    def side_effects(self) -> bool:
        """Whether running the tool changes something outside the assistant.

        Side-effect calls are journaled and never repeated blindly after a
        provider switch or restart (see agent/core.py, memory/journal.py).
        """
        if self.has_side_effects is not None:
            return self.has_side_effects
        return self.permission is not ToolPermission.SAFE

    def side_effects_for(self, arguments: dict[str, Any]) -> bool:
        """Side effects of this particular call (``git status`` has none)."""
        if self.has_side_effects is not None:
            return self.has_side_effects
        return self.permission_for(arguments) is not ToolPermission.SAFE

    def permission_for(self, arguments: dict[str, Any]) -> ToolPermission:
        """Risk of this particular call (default: the tool's static level).

        Lets one tool run read-only calls silently (``git status``) and ask
        for confirmation on changing ones (``git push``).
        """
        return self.permission

    def risk_note(self, arguments: dict[str, Any]) -> str:
        """Plain-language consequence shown in the confirmation dialog."""
        return ""

    def confirm_phrase(self, arguments: dict[str, Any]) -> str:
        """Short question to ask ALOUD in a voice conversation ("" = generic)."""
        return ""

    def blocked_reason(self, arguments: dict[str, Any]) -> str | None:
        """Refuse the call outright (never asks the user), e.g. ``rm -rf /``."""
        return None

    def verify(self, **kwargs: Any) -> bool | None:
        """Check whether this call's effect is already present.

        Used when the journal says a previous attempt has an unknown
        outcome. Return True (done), False (not done) or None (cannot tell).
        """
        return None

    @abstractmethod
    def execute(self, **kwargs: Any) -> ToolResult:
        """Execute the tool with the given arguments.

        Args:
            **kwargs: Tool-specific arguments matching the parameters schema

        Returns:
            ToolResult with status and data/error
        """
        ...

    def execute_with_timeout(
        self,
        timeout: float | None = None,
        cancel_event: threading.Event | None = None,
        **kwargs: Any,
    ) -> ToolResult:
        """Execute tool with timeout and cancellation support.

        Args:
            timeout: Override timeout in seconds (uses self.timeout if None)
            cancel_event: Event to check for cancellation
            **kwargs: Tool-specific arguments

        Returns:
            ToolResult from execution, or error on timeout/cancellation
        """
        effective_timeout = timeout or self.timeout

        # Container for result and exception
        result_holder: dict[str, Any] = {}
        calls: queue.Queue[Any] = queue.Queue()

        def _run():
            _running.calls = calls if cancel_event is not None else None
            _running.cancel_event = cancel_event  # seen by tools/_proc.py: stops child programs
            try:
                result_holder["result"] = self.execute(**kwargs)
            except Exception as exc:
                result_holder["exception"] = exc

        # Execute in thread
        thread = threading.Thread(target=_run, daemon=True)
        thread.start()
        if cancel_event is None:
            thread.join(timeout=effective_timeout)
        else:
            # Notice «Стоп» while the tool is still working, not after it.
            deadline = time.monotonic() + effective_timeout
            while thread.is_alive() and not cancel_event.is_set():
                deadline += _serve(calls)  # the time the user thinks is not the tool's
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                thread.join(timeout=min(0.03, left))

        # Check for cancellation
        if cancel_event and cancel_event.is_set():
            return ToolResult(
                status=ToolStatus.CANCELLED,
                error="Tool execution was cancelled",
                tool_name=self.name,
            )

        # Check if still running (timeout)
        if thread.is_alive():
            logger.warning("Tool '%s' timed out after %.1fs", self.name, effective_timeout)
            return ToolResult(
                status=ToolStatus.TIMEOUT,
                error=f"Tool execution timed out after {effective_timeout}s",
                tool_name=self.name,
            )

        # Check for exception
        if "exception" in result_holder:
            exc = result_holder["exception"]
            return ToolResult(
                status=ToolStatus.ERROR,
                error=str(exc),
                tool_name=self.name,
            )

        return result_holder.get(
            "result",
            ToolResult(
                status=ToolStatus.ERROR,
                error="Tool produced no result",
                tool_name=self.name,
            ),
        )

    async def execute_async(self, **kwargs: Any) -> ToolResult:
        import asyncio
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(None, lambda: self.execute(**kwargs))

    def validate(self, **kwargs: Any) -> tuple[bool, str | None]:
        """Validate arguments against the parameters schema.

        Args:
            **kwargs: Arguments to validate

        Returns:
            Tuple of (is_valid, error_message)
        """
        # Basic required-field validation
        required = self.parameters.get("required", [])
        properties = self.parameters.get("properties", {})

        for field_name in required:
            if field_name not in kwargs:
                return False, f"Missing required argument: {field_name}"

        # Type checking for provided arguments
        for key, value in kwargs.items():
            if key in properties:
                prop = properties[key]
                expected_type = prop.get("type")
                if expected_type and not self._check_type(value, expected_type):
                    return False, (
                        f"Argument '{key}' expected type '{expected_type}', "
                        f"got '{type(value).__name__}'"
                    )

        return True, None

    @staticmethod
    def _check_type(value: Any, expected: str) -> bool:
        """Check if value matches the expected JSON schema type."""
        type_map = {
            "string": str,
            "integer": int,
            "number": (int, float),
            "boolean": bool,
            "array": list,
            "object": dict,
        }
        python_type = type_map.get(expected)
        if python_type is None:
            return True  # Unknown type, allow it
        return isinstance(value, python_type)

    def to_spec(self) -> dict[str, Any]:
        """Convert tool to a spec dict for LLM tool descriptions."""
        return {
            "name": self.name,
            "description": tr(self.description),
            "parameters": tr_tree(self.parameters),
        }

    def __repr__(self) -> str:
        return f"<Tool '{self.name}' permission={self.permission.value}>"
