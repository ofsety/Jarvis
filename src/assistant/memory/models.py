"""Memory data models.

Defines the types and structures for memory entries.
"""
from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any


class MemoryType(Enum):
    """Types of memory entries."""
    FACT = "fact"           # A fact about the user or world
    PREFERENCE = "preference"  # User preference
    CONVERSATION = "conversation"  # Conversation summary
    TASK = "task"           # Task or goal information
    NOTE = "note"           # General note
    INSTRUCTION = "instruction"  # Standing instruction ("always answer briefly")
    INTEREST = "interest"   # Topic the user cares about
    STYLE = "style"         # Preferred interaction style


class Permanence(Enum):
    """Whether a memory should outlive the current context."""
    PERMANENT = "permanent"
    TEMPORARY = "temporary"  # expires at ``expires_at``


class MemoryImportance(Enum):
    """Importance levels for memory entries."""
    LOW = 1
    MEDIUM = 5
    HIGH = 10
    CRITICAL = 20


@dataclass
class MemoryEntry:
    """A single memory entry.

    Attributes:
        content: The actual memory content
        memory_type: Type of memory (fact, preference, etc.)
        importance: How important this memory is
        source: Where this memory came from
        tags: Searchable tags for categorization
        entry_id: Unique identifier
        created_at: When this memory was created
        updated_at: When this memory was last updated
        access_count: How many times this memory was accessed
        metadata: Additional metadata
    """
    content: str
    memory_type: MemoryType = MemoryType.NOTE
    importance: MemoryImportance = MemoryImportance.MEDIUM
    source: str = ""
    tags: list[str] = field(default_factory=list)
    entry_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    updated_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    access_count: int = 0
    metadata: dict[str, Any] = field(default_factory=dict)
    permanence: Permanence = Permanence.PERMANENT
    expires_at: datetime | None = None

    @property
    def is_expired(self) -> bool:
        return self.expires_at is not None and self.expires_at <= datetime.now(timezone.utc)

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary for storage."""
        return {
            "entry_id": self.entry_id,
            "content": self.content,
            "memory_type": self.memory_type.value,
            "importance": self.importance.value,
            "source": self.source,
            "tags": ",".join(self.tags),
            "created_at": self.created_at.isoformat(),
            "updated_at": self.updated_at.isoformat(),
            "access_count": self.access_count,
            "metadata": json.dumps(self.metadata, ensure_ascii=False, default=str),
            "permanence": self.permanence.value,
            "expires_at": self.expires_at.isoformat() if self.expires_at else None,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> MemoryEntry:
        """Create from dictionary (database row)."""
        return cls(
            entry_id=data.get("entry_id", str(uuid.uuid4())),
            content=data.get("content", ""),
            memory_type=MemoryType(data.get("memory_type", "note")),
            importance=MemoryImportance(data.get("importance", 5)),
            source=data.get("source", ""),
            tags=[t.strip() for t in data.get("tags", "").split(",") if t.strip()],
            created_at=datetime.fromisoformat(data["created_at"]) if "created_at" in data else datetime.now(timezone.utc),
            updated_at=datetime.fromisoformat(data["updated_at"]) if "updated_at" in data else datetime.now(timezone.utc),
            access_count=data.get("access_count", 0),
            metadata=_load_metadata(data.get("metadata")),
            permanence=Permanence(data.get("permanence") or "permanent"),
            expires_at=datetime.fromisoformat(data["expires_at"]) if data.get("expires_at") else None,
        )

    def mark_accessed(self) -> None:
        """Increment access counter."""
        self.access_count += 1
        self.updated_at = datetime.now(timezone.utc)

    def __repr__(self) -> str:
        return f"<MemoryEntry {self.memory_type.value}: {self.content[:50]}...>"

def _load_metadata(raw: Any) -> dict[str, Any]:
    """JSON metadata; legacy rows stored ``str(dict)`` and load as empty."""
    if isinstance(raw, dict):
        return raw
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}
