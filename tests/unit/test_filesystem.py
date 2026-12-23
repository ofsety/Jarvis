"""Unit tests for filesystem tools - part 1: security and read operations."""
from __future__ import annotations

import tempfile
from pathlib import Path

import pytest

from assistant.tools.base import ToolPermission
from assistant.tools.filesystem import (
    PathSecurity,
    ListDirectoryTool,
    ReadFileTool,
    SearchFilesTool,
)


@pytest.fixture
def temp_dir() -> Path:
    with tempfile.TemporaryDirectory() as tmp:
        yield Path(tmp)


@pytest.fixture
def security(temp_dir: Path) -> PathSecurity:
    return PathSecurity(allowed_roots=[temp_dir], blocked_paths=[])


class TestPathSecurity:
    def test_allowed_path(self, temp_dir: Path, security: PathSecurity) -> None:
        is_allowed, _ = security.is_allowed(temp_dir)
        assert is_allowed is True

    def test_blocked_path(self, security: PathSecurity) -> None:
        is_allowed, _ = security.is_allowed("/etc/passwd")
        assert is_allowed is False

    def test_outside_root(self, security: PathSecurity) -> None:
        is_allowed, _ = security.is_allowed("/tmp")
        assert is_allowed is False


class TestListDirectoryTool:
    def test_list_empty_dir(self, temp_dir: Path, security: PathSecurity) -> None:
        tool = ListDirectoryTool(security)
        result = tool.execute(path=str(temp_dir))
        assert result.is_success is True
        assert result.data["count"] == 0

    def test_list_with_files(self, temp_dir: Path, security: PathSecurity) -> None:
        (temp_dir / "test.txt").write_text("hello")
        (temp_dir / "subdir").mkdir()
        tool = ListDirectoryTool(security)
        result = tool.execute(path=str(temp_dir))
        assert result.data["count"] == 2

    def test_list_nonexistent(self, temp_dir: Path, security: PathSecurity) -> None:
        tool = ListDirectoryTool(security)
        result = tool.execute(path=str(temp_dir / "nonexistent"))
        assert result.is_success is False


class TestReadFileTool:
    def test_read_existing_file(self, temp_dir: Path, security: PathSecurity) -> None:
        test_file = temp_dir / "test.txt"
        test_file.write_text("Hello, World!")
        tool = ReadFileTool(security)
        result = tool.execute(path=str(test_file))
        assert result.is_success is True
        assert result.data["content"] == "Hello, World!"

    def test_read_nonexistent(self, temp_dir: Path, security: PathSecurity) -> None:
        tool = ReadFileTool(security)
        result = tool.execute(path=str(temp_dir / "nonexistent.txt"))
        assert result.is_success is False

    def test_permission_is_safe(self, security: PathSecurity) -> None:
        tool = ReadFileTool(security)
        assert tool.permission == ToolPermission.SAFE


class TestSearchFilesTool:
    def test_search_finds_files(self, temp_dir: Path, security: PathSecurity) -> None:
        (temp_dir / "test1.py").write_text("pass")
        (temp_dir / "test2.py").write_text("pass")
        (temp_dir / "other.txt").write_text("hello")
        tool = SearchFilesTool(security)
        result = tool.execute(path=str(temp_dir), pattern="*.py")
        assert result.is_success is True
        assert result.data["count"] == 2


class TestPathBlocking:
    def test_blocked_path_access(self, temp_dir: Path) -> None:
        security = PathSecurity(allowed_roots=[temp_dir])
        tool = ReadFileTool(security)
        result = tool.execute(path="/etc/passwd")
        assert result.is_success is False