"""Permission system for tool execution.

Manages permission levels and confirmation flows for tools.
Tools with higher risk levels require explicit user confirmation
before execution (ARCHITECTURE.md section 16).
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Callable

from assistant.i18n import tr
from assistant.tools.base import Tool, ToolPermission

logger = logging.getLogger(__name__)


@dataclass
class PermissionRequest:
    """Request for tool execution permission.

    Created when a tool requires confirmation before execution.
    """
    tool_name: str
    permission: ToolPermission
    arguments: dict[str, Any]
    description: str
    confirmed: bool | None = None
    #: The question for a voice confirmation («Отправить Андрею: …?»).
    spoken: str = ""

    def confirm(self) -> None:
        """Approve the tool execution."""
        self.confirmed = True
        logger.info("Permission granted for tool: %s", self.tool_name)

    def deny(self) -> None:
        """Deny the tool execution."""
        self.confirmed = False
        logger.info("Permission denied for tool: %s", self.tool_name)


@dataclass
class PermissionPolicy:
    """Policy for when confirmation is required."""
    safe_auto_execute: bool = True
    low_auto_execute: bool = True
    medium_require_confirmation: bool = True
    high_require_confirmation: bool = True
    restricted_enabled: bool = False
    #: Only for headless/test setups: approve MEDIUM when no UI can ask.
    medium_auto_without_ui: bool = False


class PermissionManager:
    """Manages tool execution permissions and confirmation flow."""

    def __init__(
        self,
        policy: PermissionPolicy | None = None,
        confirmation_callback: Callable[[PermissionRequest], bool] | None = None,
    ) -> None:
        self._policy = policy or PermissionPolicy()
        self._confirmation_callback = confirmation_callback
        self._pending_requests: list[PermissionRequest] = []
        self._history: list[PermissionRequest] = []

    @property
    def policy(self) -> PermissionPolicy:
        return self._policy

    @policy.setter
    def policy(self, value: PermissionPolicy) -> None:
        self._policy = value

    def set_confirmation_callback(
        self, callback: Callable[[PermissionRequest], bool] | None
    ) -> None:
        """Install the UI's "ask the user" function (called from worker threads)."""
        self._confirmation_callback = callback

    @property
    def has_ui(self) -> bool:
        return self._confirmation_callback is not None

    def check_permission(
        self, tool: Tool, arguments: dict[str, Any] | None = None
    ) -> tuple[bool, PermissionRequest | None]:
        """Check if a tool can be executed.

        The decision is made exclusively by the application-side policy, never
        by the LLM (ARCHITECTURE.md section 16).

        Returns:
            Tuple of (can_execute, permission_request). When the tool is
            allowed to run, the request is None. When confirmation is
            required, can_execute is False and a pending request is returned.
        """
        policy = self._policy
        args = dict(arguments or {})
        permission_for = getattr(tool, "permission_for", None)
        permission = permission_for(args) if callable(permission_for) else tool.permission

        # Every level is decided purely by the application-side policy.
        # If auto-execute is disabled for SAFE/LOW, the tool falls back to an
        # explicit confirmation request instead of silently running.
        if permission == ToolPermission.SAFE:
            if policy.safe_auto_execute:
                return True, None
            return False, self.request_permission(tool, args)

        if permission == ToolPermission.LOW:
            if policy.low_auto_execute:
                return True, None
            return False, self.request_permission(tool, args)

        if permission == ToolPermission.MEDIUM:
            if policy.medium_require_confirmation:
                return False, self.request_permission(tool, args)
            return True, None

        if permission == ToolPermission.HIGH:
            if policy.high_require_confirmation:
                return False, self.request_permission(tool, args)
            return True, None

        if permission == ToolPermission.RESTRICTED:
            if not policy.restricted_enabled:
                return False, None
            if policy.high_require_confirmation:
                return False, self.request_permission(tool, args)
            return True, None

        return True, None

    def request_permission(
        self,
        tool: Tool,
        arguments: dict[str, Any],
    ) -> PermissionRequest:
        """Create a permission request for a tool."""
        request = PermissionRequest(
            tool_name=tool.name,
            permission=_call_permission(tool, arguments),
            arguments=arguments,
            description=_describe(tool, arguments),
            spoken=_spoken(tool, arguments),
        )
        self._pending_requests.append(request)
        return request

    def confirm(self, request: PermissionRequest) -> None:
        """Approve a pending permission request."""
        request.confirm()
        self._history.append(request)
        if request in self._pending_requests:
            self._pending_requests.remove(request)

    def deny(self, request: PermissionRequest) -> None:
        """Deny a pending permission request."""
        request.deny()
        self._history.append(request)
        if request in self._pending_requests:
            self._pending_requests.remove(request)

    def process_confirmation(self, request: PermissionRequest) -> bool:
        """Process a permission request using the callback."""
        if self._confirmation_callback is not None:
            approved = self._confirmation_callback(request)
            if approved:
                self.confirm(request)
            else:
                self.deny(request)
            return approved

        # No callback: nobody can be asked, so nothing risky runs silently.
        # (Previously MEDIUM was auto-approved, e.g. move_file without asking.)
        if request.permission == ToolPermission.MEDIUM and self._policy.medium_auto_without_ui:
            self.confirm(request)
            return True

        self.deny(request)
        return False

    def get_pending_requests(self) -> list[PermissionRequest]:
        return list(self._pending_requests)

    def get_history(self) -> list[PermissionRequest]:
        return list(self._history)

    def clear_pending(self) -> None:
        self._pending_requests.clear()

    def __len__(self) -> int:
        return len(self._pending_requests)

    def __repr__(self) -> str:
        return f"<PermissionManager pending={len(self._pending_requests)}>"

def _call_permission(tool: Tool, arguments: dict[str, Any]) -> ToolPermission:
    fn = getattr(tool, "permission_for", None)
    return fn(arguments) if callable(fn) else tool.permission


def _describe(tool: Tool, arguments: dict[str, Any]) -> str:
    fn = getattr(tool, "risk_note", None)
    note = fn(arguments) if callable(fn) else ""
    return f"{tool.description}\n\n⚠ {note}" if note else tool.description


def _spoken(tool: Tool, arguments: dict[str, Any]) -> str:
    fn = getattr(tool, "confirm_phrase", None)
    try:
        phrase = fn(arguments) if callable(fn) else ""
    except Exception:  # a broken phrase must not block the confirmation itself
        phrase = ""
    if phrase:
        return phrase
    what = (tool.description or tool.name).split(".")[0].strip()
    return tr("Нужно подтверждение: {0}. Делаем?", what[:1].lower() + what[1:])


#: "high" (default) = ask only for irreversible / outward actions (delete,
#: overwrite, send, git push, force close, Claude Code edits); "medium" =
#: ask for every change.
CONFIRM_LEVELS = ("high", "medium")


def policy_for(confirm: str) -> PermissionPolicy:
    level = (confirm or "high").strip().lower()
    return PermissionPolicy(medium_require_confirmation=(level == "medium"))
