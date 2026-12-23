"""Conversation state management.

Manages the history of messages in a conversation, including
user messages, assistant responses, and tool results.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Sequence

from assistant.llm.base import Message

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ConversationTurn:
    """A single turn in the conversation.

    A turn consists of a user message and the assistant's response,
    optionally including tool calls and results.
    """
    user_message: str
    assistant_response: str = ""
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    timestamp: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary representation."""
        return {
            "user_message": self.user_message,
            "assistant_response": self.assistant_response,
            "tool_calls": self.tool_calls,
            "timestamp": self.timestamp.isoformat(),
        }


class Conversation:
    """Manages conversation history and context.

    Stores the sequence of messages and provides methods for
    adding messages, retrieving context, and managing history length.
    """

    def __init__(self, max_history: int = 50) -> None:
        self._messages: list[Message] = []
        self._turns: list[ConversationTurn] = []
        self._max_history = max_history

    def add_user_message(self, content: str) -> Message:
        """Add a user message to the conversation."""
        msg = Message(role="user", content=content)
        self._messages.append(msg)
        self._trim_history()
        return msg

    def add_assistant_message(self, content: str, tool_calls: Sequence[Message] = ()) -> Message:
        """Add an assistant message to the conversation."""
        msg = Message(
            role="assistant",
            content=content,
            tool_calls=tuple(tc.tool_calls[0] for tc in tool_calls if tc.tool_calls),
        )
        self._messages.append(msg)
        self._trim_history()
        return msg

    def add_tool_result(self, tool_call_id: str, tool_name: str, content: str) -> Message:
        """Add a tool result message to the conversation."""
        msg = Message(
            role="tool",
            content=content,
            tool_call_id=tool_call_id,
            name=tool_name,
        )
        self._messages.append(msg)
        self._trim_history()
        return msg

    def add_system_message(self, content: str) -> Message:
        """Add a system message to the conversation."""
        msg = Message(role="system", content=content)
        self._messages.append(msg)
        return msg

    def get_messages(self) -> list[Message]:
        """Get all messages in the conversation."""
        return list(self._messages)

    def get_context(self, max_messages: int | None = None) -> list[Message]:
        """Get recent messages for context.

        Args:
            max_messages: Maximum number of messages to return.
                        If None, returns all messages.
        """
        if max_messages is None:
            return list(self._messages)
        return list(self._messages[-max_messages:])

    def get_turns(self) -> list[ConversationTurn]:
        """Get all conversation turns."""
        return list(self._turns)

    def record_turn(self, turn: ConversationTurn) -> None:
        """Record a completed conversation turn."""
        self._turns.append(turn)

    def clear(self) -> None:
        """Clear all conversation history."""
        self._messages.clear()
        self._turns.clear()

    def _trim_history(self) -> None:
        """Trim history to max length, keeping system messages."""
        if len(self._messages) <= self._max_history:
            return

        # Always keep system messages
        system_msgs = [m for m in self._messages if m.role == "system"]
        other_msgs = [m for m in self._messages if m.role != "system"]

        # Trim non-system messages
        excess = len(self._messages) - self._max_history
        if excess > 0:
            other_msgs = other_msgs[excess:]
            self._messages = system_msgs + other_msgs

    @property
    def message_count(self) -> int:
        """Number of messages in the conversation."""
        return len(self._messages)

    @property
    def turn_count(self) -> int:
        """Number of completed turns."""
        return len(self._turns)

    def __len__(self) -> int:
        return len(self._messages)

    def __repr__(self) -> str:
        return f"<Conversation: {self.message_count} messages, {self.turn_count} turns>"