"""Unit tests for memory subsystem."""
from __future__ import annotations

import tempfile
from pathlib import Path

import pytest

from assistant.memory.models import MemoryEntry, MemoryType
from assistant.memory.database import Database
from assistant.memory.manager import MemoryManager


@pytest.fixture
def temp_db() -> Database:
    """Create a temporary database for tests."""
    with tempfile.TemporaryDirectory() as tmp:
        db = Database(Path(tmp) / "test.db")
        yield db
        db.close()


@pytest.fixture
def manager(temp_db: Database) -> MemoryManager:
    """Create a MemoryManager with temp database."""
    return MemoryManager(temp_db)


class TestMemoryEntry:
    def test_creation(self) -> None:
        entry = MemoryEntry(content="Test fact", memory_type=MemoryType.FACT)
        assert entry.content == "Test fact"
        assert entry.memory_type == MemoryType.FACT
        assert entry.entry_id is not None

    def test_to_dict(self) -> None:
        entry = MemoryEntry(content="Test", tags=["tag1", "tag2"])
        d = entry.to_dict()
        assert d["content"] == "Test"
        assert d["tags"] == "tag1,tag2"

    def test_from_dict(self) -> None:
        data = {
            "entry_id": "test-id",
            "content": "Test content",
            "memory_type": "fact",
            "importance": 10,
            "source": "test",
            "tags": "tag1,tag2",
            "created_at": "2024-01-01T00:00:00+00:00",
            "updated_at": "2024-01-01T00:00:00+00:00",
            "access_count": 0,
            "metadata": "{}",
        }
        entry = MemoryEntry.from_dict(data)
        assert entry.entry_id == "test-id"
        assert entry.content == "Test content"
        assert entry.tags == ["tag1", "tag2"]

    def test_mark_accessed(self) -> None:
        entry = MemoryEntry(content="Test")
        assert entry.access_count == 0
        entry.mark_accessed()
        assert entry.access_count == 1


class TestMemoryManager:
    def test_store_and_get(self, manager: MemoryManager) -> None:
        entry = MemoryEntry(content="Test fact", memory_type=MemoryType.FACT)
        entry_id = manager.store(entry)

        retrieved = manager.get(entry_id)
        assert retrieved is not None
        assert retrieved.content == "Test fact"

    def test_get_nonexistent(self, manager: MemoryManager) -> None:
        result = manager.get("nonexistent-id")
        assert result is None

    def test_search_by_content(self, manager: MemoryManager) -> None:
        manager.store(MemoryEntry(content="Python is great"))
        manager.store(MemoryEntry(content="JavaScript is okay"))

        results = manager.search(query="Python")
        assert len(results) == 1
        assert "Python" in results[0].content

    def test_search_by_type(self, manager: MemoryManager) -> None:
        manager.store(MemoryEntry(content="Fact 1", memory_type=MemoryType.FACT))
        manager.store(MemoryEntry(content="Pref 1", memory_type=MemoryType.PREFERENCE))

        results = manager.search(memory_type=MemoryType.FACT)
        assert len(results) == 1
        assert results[0].memory_type == MemoryType.FACT

    def test_search_by_tags(self, manager: MemoryManager) -> None:
        manager.store(MemoryEntry(content="Entry 1", tags=["python", "coding"]))
        manager.store(MemoryEntry(content="Entry 2", tags=["javascript"]))

        results = manager.search(tags=["python"])
        assert len(results) == 1

    def test_update(self, manager: MemoryManager) -> None:
        entry = MemoryEntry(content="Original")
        entry_id = manager.store(entry)

        success = manager.update(entry_id, content="Updated")
        assert success is True

        retrieved = manager.get(entry_id)
        assert retrieved.content == "Updated"

    def test_update_nonexistent(self, manager: MemoryManager) -> None:
        success = manager.update("nonexistent", content="test")
        assert success is False

    def test_delete(self, manager: MemoryManager) -> None:
        entry = MemoryEntry(content="To delete")
        entry_id = manager.store(entry)

        success = manager.delete(entry_id)
        assert success is True
        assert manager.get(entry_id) is None

    def test_delete_nonexistent(self, manager: MemoryManager) -> None:
        success = manager.delete("nonexistent")
        assert success is False

    def test_count(self, manager: MemoryManager) -> None:
        assert manager.count() == 0
        manager.store(MemoryEntry(content="Entry 1"))
        manager.store(MemoryEntry(content="Entry 2"))
        assert manager.count() == 2

    def test_clear_all(self, manager: MemoryManager) -> None:
        manager.store(MemoryEntry(content="Entry 1"))
        manager.store(MemoryEntry(content="Entry 2"))
        assert manager.count() == 2

        deleted = manager.clear_all()
        assert deleted == 2
        assert manager.count() == 0

    def test_len(self, manager: MemoryManager) -> None:
        assert len(manager) == 0
        manager.store(MemoryEntry(content="Test"))
        assert len(manager) == 1


class TestDatabase:
    def test_database_creation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "test.db"
            db = Database(db_path)
            assert db_path.parent.exists()
            db.close()

    def test_execute(self, temp_db: Database) -> None:
        cursor = temp_db.execute("SELECT 1")
        assert cursor.fetchone()[0] == 1