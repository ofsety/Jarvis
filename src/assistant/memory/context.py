"""Memory context retrieval for LLM integration.

Provides functions to retrieve and format memory context for LLM prompts.
"""
from __future__ import annotations

from assistant.memory.manager import MemoryManager
from assistant.memory.models import MemoryType


def get_relevant_context(
    manager: MemoryManager,
    query: str,
    max_entries: int = 5,
    max_length: int = 2000,
) -> str:
    """Get relevant memory context for a query.

    Formats matching memories as context string for LLM.

    Args:
        manager: MemoryManager instance
        query: Search query
        max_entries: Maximum entries to include
        max_length: Maximum total character length

    Returns:
        Formatted context string
    """
    entries = manager.search(query=query, limit=max_entries)
    if not entries:
        return ""

    parts = []
    current_length = 0
    for entry in entries:
        line = f"[{entry.memory_type.value}] {entry.content}"
        if current_length + len(line) > max_length:
            break
        parts.append(line)
        current_length += len(line)

    return "\n".join(parts)


def get_user_preferences(manager: MemoryManager, limit: int = 10) -> str:
    """Get user preferences as formatted context."""
    entries = manager.search(
        memory_type=MemoryType.PREFERENCE,
        limit=limit,
    )
    if not entries:
        return ""

    parts = ["User preferences:"]
    for entry in entries:
        parts.append(f"- {entry.content}")
    return "\n".join(parts)


def get_all_facts(manager: MemoryManager, limit: int = 20) -> str:
    """Get all stored facts as formatted context."""
    entries = manager.search(
        memory_type=MemoryType.FACT,
        limit=limit,
    )
    if not entries:
        return ""

    parts = ["Known facts:"]
    for entry in entries:
        parts.append(f"- {entry.content}")
    return "\n".join(parts)