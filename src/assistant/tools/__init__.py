"""Tool subsystem: protocol, registry, permissions, and built-in tools.

This module provides the extensible tool architecture described in
ARCHITECTURE.md sections 15-16. Tools implement a common interface,
register in a central registry, and can be discovered by the agent.
"""

from assistant.tools.base import (
    Tool,
    ToolResult,
    ToolStatus,
    ToolPermission,
)
from assistant.tools.permissions import (
    PermissionManager,
    PermissionPolicy,
    PermissionRequest,
)
from assistant.tools.registry import (
    ToolRegistry,
    get_default_registry,
)

__all__ = [
    # Tool protocol
    "Tool",
    "ToolResult",
    "ToolStatus",
    "ToolPermission",
    # Permissions
    "PermissionManager",
    "PermissionPolicy",
    "PermissionRequest",
    # Registry
    "ToolRegistry",
    "get_default_registry",
]