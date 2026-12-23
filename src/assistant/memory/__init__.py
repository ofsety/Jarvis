"""Memory subsystem: persistence, retrieval, and management.

Implements the memory system described in ARCHITECTURE.md section 11.
Provides SQLite-based persistence for long-term memory, user preferences,
and conversation history.
"""

from assistant.memory.models import (
    MemoryEntry,
    MemoryType,
    MemoryImportance,
)
from assistant.memory.manager import MemoryManager
from assistant.memory.database import Database, get_default_database

__all__ = [
    # Models
    "MemoryEntry",
    "MemoryType",
    "MemoryImportance",
    # Manager
    "MemoryManager",
    # Database
    "Database",
    "get_default_database",
]