"""Windows clipboard: text and files (CF_UNICODETEXT, CF_HDROP).

``clipboard`` lets Jarvis read what the user copied (to translate, retell,
save it) and copy text or files himself (a prompt from ChatGPT, a file to
paste into a chat). Other tools take ``from_clipboard`` so long texts move
between steps without being retyped by the model.
"""
from __future__ import annotations

import logging
import struct
from pathlib import Path
from typing import Any

from assistant.i18n import tr
from assistant.tools.base import Tool, ToolPermission, ToolResult

logger = logging.getLogger(__name__)

READ_LIMIT = 12000


def dropfiles(paths: list[Path]) -> bytes:
    """CF_HDROP data: DROPFILES {pFiles=20, pt=(0,0), fNC=0, fWide=1} + NUL-separated UTF-16 paths + NUL."""
    names = "".join(str(p) + "\0" for p in paths) + "\0"
    return struct.pack("<IiiII", 20, 0, 0, 0, 1) + names.encode("utf-16-le")


class Clipboard:
    """pywin32 clipboard access (one open/close per call)."""

    def _open(self) -> Any:
        import win32clipboard  # type: ignore

        for _ in range(10):  # another program may hold it for a moment
            try:
                win32clipboard.OpenClipboard()
                return win32clipboard
            except Exception:
                import time

                time.sleep(0.05)
        raise RuntimeError(tr("буфер обмена занят другой программой"))

    def read(self) -> dict[str, Any]:
        import win32con  # type: ignore

        cb = self._open()
        try:
            if cb.IsClipboardFormatAvailable(win32con.CF_HDROP):
                return {"files": [str(p) for p in cb.GetClipboardData(win32con.CF_HDROP)]}
            if cb.IsClipboardFormatAvailable(win32con.CF_UNICODETEXT):
                return {"text": str(cb.GetClipboardData(win32con.CF_UNICODETEXT))}
            return {}
        finally:
            cb.CloseClipboard()

    def copy_text(self, text: str) -> None:
        import win32con  # type: ignore

        cb = self._open()
        try:
            cb.EmptyClipboard()
            cb.SetClipboardData(win32con.CF_UNICODETEXT, text)
        finally:
            cb.CloseClipboard()

    def copy_files(self, paths: list[Path]) -> None:
        import win32con  # type: ignore

        data = dropfiles(paths)
        cb = self._open()
        try:
            cb.EmptyClipboard()
            cb.SetClipboardData(win32con.CF_HDROP, data)
        finally:
            cb.CloseClipboard()


_DEFAULT = Clipboard()


def clipboard_text(clipboard: Clipboard | None = None) -> str:
    """The copied text (for tools that take ``from_clipboard``)."""
    return str((clipboard or _DEFAULT).read().get("text") or "")


class ClipboardTool(Tool):
    name = "clipboard"
    group = "clipboard"
    description = ("Буфер обмена: action = read (что скопировано: текст или файлы — перевести, пересказать, "
                   "сохранить) | copy_text (text) | copy_files (paths — файлы, чтобы вставить их Ctrl+V в "
                   "чат, письмо, папку).")
    permission = ToolPermission.LOW
    has_side_effects = False
    parameters = {"type": "object", "properties": {
        "action": {"type": "string", "enum": ["read", "copy_text", "copy_files"]},
        "text": {"type": "string"}, "paths": {"type": "array", "items": {"type": "string"}}},
        "required": ["action"]}

    def __init__(self, clipboard: Clipboard | None = None) -> None:
        self.clipboard = clipboard or _DEFAULT

    def permission_for(self, arguments: dict[str, Any]) -> ToolPermission:
        # what was copied (maybe a password) goes to the language model
        return ToolPermission.MEDIUM if arguments.get("action") == "read" else ToolPermission.LOW

    def risk_note(self, arguments: dict[str, Any]) -> str:
        if arguments.get("action") == "read":
            return tr("Содержимое буфера обмена будет передано языковой модели (облачному провайдеру).")
        return ""

    def execute(self, **kwargs: Any) -> ToolResult:
        action = str(kwargs.get("action") or "")
        try:
            if action == "read":
                data = self.clipboard.read()
                if "text" in data:
                    from assistant.config.logging import redact

                    text = redact(data["text"])  # API keys / tokens never reach the model
                    data = {"text": text[:READ_LIMIT], "chars": len(text), "truncated": len(text) > READ_LIMIT}
                return ToolResult.success(data=data or {"empty": True}, tool_name=self.name)
            if action == "copy_text":
                text = str(kwargs.get("text") or "")
                if not text:
                    return ToolResult.failure(tr("Нечего копировать"), tool_name=self.name)
                self.clipboard.copy_text(text)
                return ToolResult.success(data={"copied_chars": len(text)}, tool_name=self.name)
            if action == "copy_files":
                paths = [Path(str(p)).expanduser() for p in kwargs.get("paths") or []]
                missing = [str(p) for p in paths if not p.exists()]
                if not paths or missing:
                    return ToolResult.failure(tr("Нет файлов: {0}", ', '.join(missing) or tr("не указаны")),
                                              tool_name=self.name)
                self.clipboard.copy_files([p.resolve() for p in paths])
                return ToolResult.success(data={"copied_files": [p.name for p in paths]}, tool_name=self.name)
            return ToolResult.failure(tr("Неизвестное действие {0}", action), tool_name=self.name)
        except Exception as exc:
            return ToolResult.failure(tr("Буфер обмена: {0}: {1}", type(exc).__name__, exc), tool_name=self.name)


def register_clipboard_tools(registry: Any, session: Any = None) -> None:
    registry.register(ClipboardTool())
