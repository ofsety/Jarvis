"""Memory manager - part 1: CRUD operations."""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Sequence

from assistant.memory.database import Database, get_default_database
from assistant.memory.match import meaning, related_fact, same_fact, score
from assistant.memory.models import MemoryEntry, MemoryImportance, MemoryType

logger = logging.getLogger(__name__)

#: Entries looked through when matching by meaning (a personal memory is small).
MAX_SCAN = 1000


class MemoryManager:
    """Manages memory entries with persistence and retrieval."""

    def __init__(self, database: Database | None = None) -> None:
        self._db = database or get_default_database()

    @property
    def database(self) -> Database:
        return self._db

    def store(self, entry: MemoryEntry) -> str:
        """Store a memory entry. Returns entry_id."""
        conn = self._db.connect()
        data = entry.to_dict()
        conn.execute(
            """INSERT OR REPLACE INTO memories
            (entry_id, content, memory_type, importance, source, tags,
             created_at, updated_at, access_count, metadata, permanence, expires_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (data["entry_id"], data["content"], data["memory_type"],
             data["importance"], data["source"], data["tags"],
             data["created_at"], data["updated_at"], data["access_count"],
             data["metadata"], data["permanence"], data["expires_at"]),
        )
        conn.commit()
        return entry.entry_id

    def get(self, entry_id: str) -> MemoryEntry | None:
        """Get a memory entry by ID."""
        cursor = self._db.execute("SELECT * FROM memories WHERE entry_id = ?", (entry_id,))
        row = cursor.fetchone()
        if row is None:
            return None
        entry = MemoryEntry.from_dict(dict(row))
        entry.mark_accessed()
        self._update_access_count(entry_id, entry.access_count)
        return entry

    def search(
        self,
        query: str = "",
        memory_type: MemoryType | None = None,
        tags: Sequence[str] = (),
        limit: int = 10,
        min_importance: MemoryImportance | None = None,
        touch: bool = True,
    ) -> list[MemoryEntry]:
        """Search memory entries with filters (literal text; see :meth:`find`).

        ``touch=False`` does not count this as a use of the entries (building a
        prompt reads them on every request)."""
        conditions: list[str] = ["(expires_at IS NULL OR expires_at > ?)"]
        params: list[Any] = [datetime.now(timezone.utc).isoformat()]

        if query:
            conditions.append("(content LIKE ? OR tags LIKE ?)")
            params.extend([f"%{query}%", f"%{query}%"])
        if memory_type:
            conditions.append("memory_type = ?")
            params.append(memory_type.value)
        if tags:
            tag_conditions = " OR ".join(["tags LIKE ?"] * len(tags))
            conditions.append(f"({tag_conditions})")
            params.extend([f"%{tag}%" for tag in tags])
        if min_importance:
            conditions.append("importance >= ?")
            params.append(min_importance.value)

        where = f"WHERE {' AND '.join(conditions)}" if conditions else ""
        sql = f"SELECT * FROM memories {where} ORDER BY importance DESC, access_count DESC, created_at DESC LIMIT ?"
        params.append(limit)

        cursor = self._db.execute(sql, params)
        entries = []
        for row in cursor.fetchall():
            entry = MemoryEntry.from_dict(dict(row))
            entries.append(entry)
            if touch:
                self._update_access_count(entry.entry_id, entry.access_count + 1)
        return entries

    def find(self, query: str, limit: int = 10, *, touch: bool = True) -> list[MemoryEntry]:
        """Entries related to ``query`` by meaning, best first: word forms and
        topics count («город», «где я живу» -> «Пользователь живёт в …»)."""
        wanted = meaning(query)
        ranked = []
        for entry in self.search(limit=MAX_SCAN, touch=False):
            points = score(wanted, meaning(f"{entry.content} {' '.join(entry.tags)}"))
            if query.strip() and query.strip().lower() in entry.content.lower():
                points += 3
            if points > 0:
                ranked.append((points, entry))
        ranked.sort(key=lambda pair: -pair[0])  # stable: importance order inside equal scores
        found = [entry for _, entry in ranked[:limit]]
        if touch:
            for entry in found:
                self._update_access_count(entry.entry_id, entry.access_count + 1)
        return found

    def find_related(self, content: str, limit: int = 3) -> tuple[MemoryEntry | None, list[MemoryEntry]]:
        """``(same fact in other words or None, entries probably about the same thing)``."""
        exact = self.find_duplicate(content)
        if exact is not None:
            return exact, []
        new = meaning(content)
        related = []
        for entry in self.search(limit=MAX_SCAN, touch=False):
            old = meaning(entry.content)
            if same_fact(new, old):
                return entry, []
            if related_fact(new, old):
                related.append(entry)
        return None, related[:limit]

    def update(self, entry_id: str, **kwargs: Any) -> bool:
        """Update a memory entry."""
        entry = self.get(entry_id)
        if entry is None:
            return False
        allowed = {"content", "importance", "source", "tags", "metadata",
                   "memory_type", "permanence", "expires_at"}
        for key, value in kwargs.items():
            if key in allowed:
                setattr(entry, key, value)
        entry.updated_at = datetime.now(timezone.utc)
        self.store(entry)
        return True

    def find_duplicate(self, content: str) -> MemoryEntry | None:
        """Exact (case-insensitive) duplicate, to avoid storing a fact twice."""
        row = self._db.execute(
            "SELECT * FROM memories WHERE ulower(content) = ulower(?) LIMIT 1", (content.strip(),)
        ).fetchone()
        return MemoryEntry.from_dict(dict(row)) if row else None

    def purge_expired(self) -> int:
        """Delete temporary memories whose time has passed."""
        cursor = self._db.execute(
            "DELETE FROM memories WHERE expires_at IS NOT NULL AND expires_at <= ?",
            (datetime.now(timezone.utc).isoformat(),),
        )
        self._db.commit()
        return cursor.rowcount

    def delete(self, entry_id: str) -> bool:
        """Delete a memory entry."""
        cursor = self._db.execute("DELETE FROM memories WHERE entry_id = ?", (entry_id,))
        self._db.commit()
        return cursor.rowcount > 0

    def clear_all(self) -> int:
        """Delete all memory entries."""
        cursor = self._db.execute("DELETE FROM memories")
        self._db.commit()
        return cursor.rowcount

    def count(self, memory_type: MemoryType | None = None) -> int:
        """Count memory entries."""
        if memory_type:
            cursor = self._db.execute(
                "SELECT COUNT(*) FROM memories WHERE memory_type = ?",
                (memory_type.value,),
            )
        else:
            cursor = self._db.execute("SELECT COUNT(*) FROM memories")
        return cursor.fetchone()[0]

    def _update_access_count(self, entry_id: str, count: int) -> None:
        """Update access count for an entry."""
        self._db.execute(
            "UPDATE memories SET access_count = ? WHERE entry_id = ?",
            (count, entry_id),
        )
        self._db.commit()

    def __len__(self) -> int:
        return self.count()

    def __repr__(self) -> str:
        return f"<MemoryManager entries={len(self)}>"