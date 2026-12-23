"""Unit tests for filesystem tools - part 2: write operations."""
from __future__ import annotations

import tempfile
from pathlib import Path

import pytest

from assistant.tools.base import ToolPermission
from assistant.tools.filesystem import (
    PathSecurity,
    WriteFileTool,
    MoveFileTool,
    CopyFileTool,
    DeleteFileTool,
)


@pytest.fixture
def temp_dir() -> Path:
    with tempfile.TemporaryDirectory() as tmp:
        yield Path(tmp)


@pytest.fixture
def security(temp_dir: Path) -> PathSecurity:
    return PathSecurity(allowed_roots=[temp_dir], blocked_paths=[])


class TestWriteFileTool:
    def test_write_new_file(self, temp_dir: Path, security: PathSecurity) -> None:
        tool = WriteFileTool(security)
        result = tool.execute(path=str(temp_dir / "new.txt"), content="Hello")
        assert result.is_success is True
        assert (temp_dir / "new.txt").read_text() == "Hello"

    def test_write_append(self, temp_dir: Path, security: PathSecurity) -> None:
        test_file = temp_dir / "append.txt"
        test_file.write_text("Hello")
        tool = WriteFileTool(security)
        result = tool.execute(path=str(test_file), content=" World", append=True)
        assert result.is_success is True
        assert test_file.read_text() == "Hello World"

    def test_permission_is_low(self, security: PathSecurity) -> None:
        tool = WriteFileTool(security)
        assert tool.permission == ToolPermission.LOW


    def test_overwrite_is_high_and_says_so(self, temp_dir: Path, security: PathSecurity) -> None:
        from assistant.tools.permissions import PermissionManager, policy_for

        tool = WriteFileTool(security)
        target = temp_dir / "notes.txt"
        new = {"path": str(target), "content": "x"}
        assert tool.permission_for(new) == ToolPermission.LOW  # a new file
        target.write_text("старое содержимое", encoding="utf-8")
        assert tool.permission_for(new) == ToolPermission.HIGH  # would replace content
        assert tool.permission_for({**new, "append": True}) == ToolPermission.LOW
        manager = PermissionManager(policy=policy_for("high"))
        allowed, request = manager.check_permission(tool, new)
        assert not allowed and request is not None
        assert "notes.txt" in request.spoken and "перезаписан" in request.description

class TestMoveFileTool:
    def test_move_file(self, temp_dir: Path, security: PathSecurity) -> None:
        src = temp_dir / "source.txt"
        src.write_text("content")
        dst = temp_dir / "destination.txt"
        tool = MoveFileTool(security)
        result = tool.execute(source=str(src), destination=str(dst))
        assert result.is_success is True
        assert dst.exists()
        assert not src.exists()

    def test_permission_is_low_because_it_never_overwrites(self, security: PathSecurity) -> None:
        # An existing destination is refused (see test above), so a move loses nothing.
        tool = MoveFileTool(security)
        assert tool.permission == ToolPermission.LOW


class TestCopyFileTool:
    def test_copy_file(self, temp_dir: Path, security: PathSecurity) -> None:
        src = temp_dir / "original.txt"
        src.write_text("content")
        dst = temp_dir / "copy.txt"
        tool = CopyFileTool(security)
        result = tool.execute(source=str(src), destination=str(dst))
        assert result.is_success is True
        assert dst.exists()
        assert src.exists()

    def test_permission_is_low(self, security: PathSecurity) -> None:
        tool = CopyFileTool(security)
        assert tool.permission == ToolPermission.LOW


class TestDeleteFileTool:
    def test_delete_file(self, temp_dir: Path, security: PathSecurity) -> None:
        test_file = temp_dir / "to_delete.txt"
        test_file.write_text("delete me")
        tool = DeleteFileTool(security)
        result = tool.execute(path=str(test_file))
        assert result.is_success is True
        assert not test_file.exists()

    def test_delete_nonexistent(self, temp_dir: Path, security: PathSecurity) -> None:
        tool = DeleteFileTool(security)
        result = tool.execute(path=str(temp_dir / "nonexistent.txt"))
        assert result.is_success is False

    def test_permission_is_high(self, security: PathSecurity) -> None:
        tool = DeleteFileTool(security)
        assert tool.permission == ToolPermission.HIGH

class TestVerifyForJournal:
    """verify() answers "is the effect already on disk?" for unknown outcomes."""

    def _sec(self, tmp_path):
        from assistant.tools.filesystem import PathSecurity

        return PathSecurity(allowed_roots=[tmp_path])

    def test_write_verify(self, tmp_path) -> None:
        from assistant.tools.filesystem import WriteFileTool

        tool = WriteFileTool(self._sec(tmp_path))
        target = tmp_path / "a.txt"
        assert tool.verify(path=str(target), content="x") is False
        tool.execute(path=str(target), content="hello")
        assert tool.verify(path=str(target), content="hello") is True
        assert tool.verify(path=str(target), content="other") is False
        assert tool.verify(path=str(target), content="llo", append=True) is True
        assert tool.verify(path=str(target), content="zzz", append=True) is None

    def test_move_copy_delete_mkdir_verify(self, tmp_path) -> None:
        from assistant.tools.filesystem import (
            CopyFileTool, CreateDirectoryTool, DeleteFileTool, MoveFileTool,
        )

        sec = self._sec(tmp_path)
        src, dst = tmp_path / "s.txt", tmp_path / "d.txt"
        src.write_text("data", encoding="utf-8")
        move = MoveFileTool(sec)
        assert move.verify(source=str(src), destination=str(dst)) is False
        src.rename(dst)
        assert move.verify(source=str(src), destination=str(dst)) is True
        copy = CopyFileTool(sec)
        copy_dst = tmp_path / "c.txt"
        assert copy.verify(source=str(dst), destination=str(copy_dst)) is False
        copy_dst.write_text("data", encoding="utf-8")
        assert copy.verify(source=str(dst), destination=str(copy_dst)) is True
        delete = DeleteFileTool(sec)
        assert delete.verify(path=str(copy_dst)) is False
        copy_dst.unlink()
        assert delete.verify(path=str(copy_dst)) is True
        mkdir = CreateDirectoryTool(sec)
        assert mkdir.verify(path=str(tmp_path / "new")) is False
        (tmp_path / "new").mkdir()
        assert mkdir.verify(path=str(tmp_path / "new")) is True
