"""Filesystem tools for controlled file access."""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from assistant.i18n import tr
from assistant.tools.base import Tool, ToolResult, ToolPermission

logger = logging.getLogger(__name__)


@dataclass
class PathSecurity:
    """Enforces path access restrictions."""
    allowed_roots: list[Path] = field(default_factory=list)
    blocked_paths: list[Path] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not self.allowed_roots:
            self.allowed_roots = [Path.home()]
        self.blocked_paths = [Path("/etc"), Path("/sys"), Path("/proc")]

    def is_allowed(self, path: Path | str) -> tuple[bool, str]:
        try:
            resolved = Path(path).resolve()
        except (OSError, ValueError) as exc:
            return False, f"Invalid path: {exc}"
        for blocked in self.blocked_paths:
            try:
                if resolved.is_relative_to(blocked):
                    return False, f"Path blocked: {blocked}"
            except ValueError:
                pass
        for root in self.allowed_roots:
            try:
                if resolved.is_relative_to(root):
                    return True, ""
            except ValueError:
                pass
        return False, "Path outside allowed directories"

    def resolve_safe(self, path: Path | str) -> Path:
        resolved = Path(path).resolve()
        is_allowed, reason = self.is_allowed(resolved)
        if not is_allowed:
            raise PermissionError(reason)
        return resolved


_default_security = PathSecurity()


class ListDirectoryTool(Tool):
    """List contents of a directory. SAFE tool."""

    name = "list_directory"
    group = "files"
    description = "List files and directories in a given path"
    permission = ToolPermission.SAFE
    parameters = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "Directory path to list"},
            "pattern": {"type": "string", "description": "Optional glob pattern"},
        },
        "required": ["path"],
    }

    def __init__(self, security: PathSecurity | None = None) -> None:
        self._security = security or _default_security

    def execute(self, **kwargs) -> ToolResult:
        dir_path = kwargs.get("path", "")
        pattern = kwargs.get("pattern")
        try:
            resolved = self._security.resolve_safe(dir_path)
            if not resolved.exists():
                return ToolResult.failure(f"Path does not exist: {dir_path}", tool_name=self.name)
            if not resolved.is_dir():
                return ToolResult.failure(f"Not a directory: {dir_path}", tool_name=self.name)
            entries = []
            iterator = resolved.glob(pattern) if pattern else resolved.iterdir()
            for entry in sorted(iterator):
                try:
                    stat = entry.stat()
                    entries.append({
                        "name": entry.name,
                        "path": str(entry),
                        "type": "dir" if entry.is_dir() else "file",
                        "size": stat.st_size if entry.is_file() else None,
                    })
                except (OSError, PermissionError):
                    continue
            return ToolResult.success(
                data={"path": str(resolved), "entries": entries, "count": len(entries)},
                tool_name=self.name,
            )
        except PermissionError as exc:
            return ToolResult.failure(str(exc), tool_name=self.name)
        except Exception as exc:
            return ToolResult.failure(str(exc), tool_name=self.name)


class ReadFileTool(Tool):
    """Read contents of a file. SAFE tool."""

    name = "read_file"
    group = "files"
    description = "Read the contents of a text file"
    permission = ToolPermission.SAFE
    parameters = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "Path to the file"},
            "encoding": {"type": "string", "description": "File encoding (default: utf-8)"},
        },
        "required": ["path"],
    }

    def __init__(self, security: PathSecurity | None = None) -> None:
        self._security = security or _default_security
        self.max_size = 1024 * 1024

    def execute(self, **kwargs) -> ToolResult:
        file_path = kwargs.get("path", "")
        encoding = kwargs.get("encoding", "utf-8")
        try:
            resolved = self._security.resolve_safe(file_path)
            if not resolved.exists():
                return ToolResult.failure(f"File does not exist: {file_path}", tool_name=self.name)
            if not resolved.is_file():
                return ToolResult.failure(f"Not a file: {file_path}", tool_name=self.name)
            size = resolved.stat().st_size
            if size > self.max_size:
                return ToolResult.failure(f"File too large ({size} bytes)", tool_name=self.name)
            content = resolved.read_text(encoding=encoding, errors="replace")
            return ToolResult.success(
                data={"path": str(resolved), "content": content, "size": size},
                tool_name=self.name,
            )
        except PermissionError as exc:
            return ToolResult.failure(str(exc), tool_name=self.name)
        except Exception as exc:
            return ToolResult.failure(str(exc), tool_name=self.name)


class SearchFilesTool(Tool):
    """Search for files by name pattern. SAFE tool."""

    name = "search_files"
    group = "files"
    description = "Search for files and directories by name pattern"
    permission = ToolPermission.SAFE
    parameters = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "Starting directory"},
            "pattern": {"type": "string", "description": "Glob pattern"},
            "recursive": {"type": "boolean", "description": "Search recursively"},
        },
        "required": ["path", "pattern"],
    }

    def __init__(self, security: PathSecurity | None = None) -> None:
        self._security = security or _default_security

    def execute(self, **kwargs) -> ToolResult:
        start_path = kwargs.get("path", "")
        pattern = kwargs.get("pattern", "*")
        recursive = kwargs.get("recursive", True)
        try:
            resolved = self._security.resolve_safe(start_path)
            if not resolved.exists():
                return ToolResult.failure(f"Path does not exist: {start_path}", tool_name=self.name)
            if not resolved.is_dir():
                return ToolResult.failure(f"Not a directory: {start_path}", tool_name=self.name)
            matches = list(resolved.rglob(pattern)) if recursive else list(resolved.glob(pattern))
            results = []
            for match in matches[:100]:
                try:
                    results.append({
                        "name": match.name,
                        "path": str(match),
                        "type": "dir" if match.is_dir() else "file",
                    })
                except (OSError, PermissionError):
                    continue
            return ToolResult.success(
                data={"results": results, "count": len(results)},
                tool_name=self.name,
            )
        except PermissionError as exc:
            return ToolResult.failure(str(exc), tool_name=self.name)
        except Exception as exc:
            return ToolResult.failure(str(exc), tool_name=self.name)


class WriteFileTool(Tool):
    """Write content to a file. LOW risk tool."""

    name = "write_file"
    group = "files"
    description = "Write content to a file"
    permission = ToolPermission.LOW
    parameters = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "Path to the file"},
            "content": {"type": "string", "description": "Content to write"},
            "append": {"type": "boolean", "description": "Append instead of overwrite"},
        },
        "required": ["path", "content"],
    }

    def __init__(self, security: PathSecurity | None = None) -> None:
        self._security = security or _default_security

    def _overwrites(self, arguments: dict) -> Path | None:
        if arguments.get("append"):
            return None
        try:
            resolved = self._security.resolve_safe(str(arguments.get("path", "")))
        except Exception:
            return None
        return resolved if resolved.is_file() and resolved.stat().st_size > 0 else None

    def permission_for(self, arguments: dict) -> ToolPermission:
        # Creating or appending is harmless; replacing existing content is not.
        return ToolPermission.HIGH if self._overwrites(arguments) else ToolPermission.LOW

    def risk_note(self, arguments: dict) -> str:
        target = self._overwrites(arguments)
        return tr("Файл {0} уже существует и будет перезаписан.", target) if target else ""

    def confirm_phrase(self, arguments: dict) -> str:
        target = self._overwrites(arguments)
        return tr("Файл {0} уже есть. Перезаписываем?", target.name) if target else ""

    def execute(self, **kwargs) -> ToolResult:
        file_path = kwargs.get("path", "")
        content = kwargs.get("content", "")
        append = kwargs.get("append", False)
        try:
            resolved = self._security.resolve_safe(file_path)
            if not resolved.parent.exists():
                return ToolResult.failure(
                    f"Parent directory does not exist: {resolved.parent}",
                    tool_name=self.name,
                )
            mode = "a" if append else "w"
            with open(resolved, mode, encoding="utf-8") as f:
                f.write(content)
            return ToolResult.success(
                data={"path": str(resolved), "append": append},
                tool_name=self.name,
            )
        except PermissionError as exc:
            return ToolResult.failure(str(exc), tool_name=self.name)
        except Exception as exc:
            return ToolResult.failure(str(exc), tool_name=self.name)


    def verify(self, **kwargs) -> bool | None:
        """Is the content already on disk? (journal: unknown outcome)."""
        try:
            resolved = self._security.resolve_safe(kwargs.get("path", ""))
            if not resolved.is_file():
                return False
            data = resolved.read_text(encoding="utf-8", errors="replace")
        except Exception:
            return None
        content = str(kwargs.get("content", ""))
        if kwargs.get("append"):
            # A matching tail means it was appended; otherwise we cannot tell.
            return True if content and data.endswith(content) else None
        return data == content


class MoveFileTool(Tool):
    """Move or rename a file. MEDIUM risk tool."""

    name = "move_file"
    group = "files"
    description = "Move or rename a file or directory"
    # Never overwrites (an existing destination is refused), so nothing is lost.
    permission = ToolPermission.LOW
    parameters = {
        "type": "object",
        "properties": {
            "source": {"type": "string", "description": "Source path"},
            "destination": {"type": "string", "description": "Destination path"},
        },
        "required": ["source", "destination"],
    }

    def __init__(self, security: PathSecurity | None = None) -> None:
        self._security = security or _default_security

    def execute(self, **kwargs) -> ToolResult:
        import shutil
        source = kwargs.get("source", "")
        destination = kwargs.get("destination", "")
        try:
            src = self._security.resolve_safe(source)
            dst = self._security.resolve_safe(destination)
            if not src.exists():
                return ToolResult.failure(f"Source does not exist: {source}", tool_name=self.name)
            if dst.exists():
                return ToolResult.failure(f"Destination exists: {destination}", tool_name=self.name)
            shutil.move(str(src), str(dst))
            return ToolResult.success(
                data={"source": str(src), "destination": str(dst)},
                tool_name=self.name,
            )
        except PermissionError as exc:
            return ToolResult.failure(str(exc), tool_name=self.name)
        except Exception as exc:
            return ToolResult.failure(str(exc), tool_name=self.name)


    def verify(self, **kwargs) -> bool | None:
        try:
            src = self._security.resolve_safe(kwargs.get("source", ""))
            dst = self._security.resolve_safe(kwargs.get("destination", ""))
        except Exception:
            return None
        if dst.exists() and not src.exists():
            return True
        if src.exists() and not dst.exists():
            return False
        return None


class CopyFileTool(Tool):
    """Copy a file. LOW risk tool."""

    name = "copy_file"
    group = "files"
    description = "Copy a file or directory"
    permission = ToolPermission.LOW
    parameters = {
        "type": "object",
        "properties": {
            "source": {"type": "string", "description": "Source path"},
            "destination": {"type": "string", "description": "Destination path"},
        },
        "required": ["source", "destination"],
    }

    def __init__(self, security: PathSecurity | None = None) -> None:
        self._security = security or _default_security

    def execute(self, **kwargs) -> ToolResult:
        import shutil
        source = kwargs.get("source", "")
        destination = kwargs.get("destination", "")
        try:
            src = self._security.resolve_safe(source)
            dst = self._security.resolve_safe(destination)
            if not src.exists():
                return ToolResult.failure(f"Source does not exist: {source}", tool_name=self.name)
            if dst.exists():
                return ToolResult.failure(f"Destination exists: {destination}", tool_name=self.name)
            if src.is_dir():
                shutil.copytree(str(src), str(dst))
            else:
                shutil.copy2(str(src), str(dst))
            return ToolResult.success(
                data={"source": str(src), "destination": str(dst)},
                tool_name=self.name,
            )
        except PermissionError as exc:
            return ToolResult.failure(str(exc), tool_name=self.name)
        except Exception as exc:
            return ToolResult.failure(str(exc), tool_name=self.name)


    def verify(self, **kwargs) -> bool | None:
        try:
            src = self._security.resolve_safe(kwargs.get("source", ""))
            dst = self._security.resolve_safe(kwargs.get("destination", ""))
        except Exception:
            return None
        if not dst.exists():
            return False if src.exists() else None
        if src.is_file() and dst.is_file():
            return src.stat().st_size == dst.stat().st_size or None
        return True


class DeleteFileTool(Tool):
    """Delete a file. HIGH risk tool."""

    name = "delete_file"
    group = "files"
    description = "Delete a file or empty directory"
    permission = ToolPermission.HIGH
    parameters = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "Path to delete"},
        },
        "required": ["path"],
    }

    def __init__(self, security: PathSecurity | None = None) -> None:
        self._security = security or _default_security

    def confirm_phrase(self, arguments: dict) -> str:
        return tr("Точно удаляем {0}?", Path(str(arguments.get('path', ''))).name or tr("файл"))

    def execute(self, **kwargs) -> ToolResult:
        file_path = kwargs.get("path", "")
        try:
            resolved = self._security.resolve_safe(file_path)
            if not resolved.exists():
                return ToolResult.failure(f"Path does not exist: {file_path}", tool_name=self.name)
            if resolved.is_dir():
                resolved.rmdir()
            else:
                resolved.unlink()
            return ToolResult.success(
                data={"path": str(resolved), "deleted": True},
                tool_name=self.name,
            )
        except PermissionError as exc:
            return ToolResult.failure(str(exc), tool_name=self.name)
        except Exception as exc:
            return ToolResult.failure(str(exc), tool_name=self.name)


    def verify(self, **kwargs) -> bool | None:
        try:
            return not self._security.resolve_safe(kwargs.get("path", "")).exists()
        except Exception:
            return None


class CreateDirectoryTool(Tool):
    """Create a directory. SAFE_ACTION tool."""
    name = "create_directory"
    group = "files"
    description = "Create a directory (and parents)"
    permission = ToolPermission.SAFE_ACTION
    parameters = {
        "type": "object",
        "properties": {"path": {"type": "string", "description": "Directory path"}},
        "required": ["path"],
    }

    def __init__(self, security: PathSecurity | None = None) -> None:
        self._security = security or _default_security

    def execute(self, **kwargs) -> ToolResult:
        dir_path = kwargs.get("path", "")
        try:
            resolved = self._security.resolve_safe(dir_path)
            resolved.mkdir(parents=True, exist_ok=True)
            return ToolResult.success(data={"path": str(resolved), "created": True}, tool_name=self.name)
        except PermissionError as exc:
            return ToolResult.failure(str(exc), tool_name=self.name)
        except Exception as exc:
            return ToolResult.failure(str(exc), tool_name=self.name)

    def verify(self, **kwargs) -> bool | None:
        try:
            return self._security.resolve_safe(kwargs.get("path", "")).is_dir()
        except Exception:
            return None


def register_filesystem_tools(registry: Any = None, security: PathSecurity | None = None) -> None:
    """Register all filesystem tools."""
    from assistant.tools.registry import get_default_registry
    # ToolRegistry defines __len__, so an empty registry is falsy; an explicit
    # None check keeps the tools in the caller's registry.
    target = registry if registry is not None else get_default_registry()
    sec = security if security is not None else _default_security
    _fs_names = {
        ListDirectoryTool: "filesystem_list_directory",
        ReadFileTool: "filesystem_read_file",
        SearchFilesTool: "filesystem_search_files",
        WriteFileTool: "filesystem_create_file",
        MoveFileTool: "filesystem_move_file",
        CopyFileTool: "filesystem_copy_file",
        DeleteFileTool: "filesystem_delete_file",
    }
    for tool_class in [ListDirectoryTool, ReadFileTool, SearchFilesTool,
                       WriteFileTool, MoveFileTool, CopyFileTool, DeleteFileTool, CreateDirectoryTool]:
        instance = tool_class(sec)
        target.register(instance)
        alias = _fs_names.get(tool_class)
        if alias:
            target.register_alias(alias, instance)
        if tool_class is MoveFileTool:
            target.register_alias("filesystem_rename_file", instance)
        if tool_class is CreateDirectoryTool:
            target.register_alias("filesystem_create_directory", instance)
        if tool_class is CreateDirectoryTool:
            target.register_alias("filesystem_create_directory", instance)
