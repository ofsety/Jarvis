"""Base UI abstractions.

Defines interfaces and types for user interface implementations.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Callable


class UIState(Enum):
    """UI state."""
    IDLE = "idle"
    WAITING_INPUT = "waiting_input"
    PROCESSING = "processing"
    SPEAKING = "speaking"
    LISTENING = "listening"
    ERROR = "error"


class MessageRole(Enum):
    """Role of a message sender."""
    USER = "user"
    ASSISTANT = "assistant"
    SYSTEM = "system"
    TOOL = "tool"
    ERROR = "error"


@dataclass
class DisplayMessage:
    """A message to display."""
    content: str
    role: MessageRole = MessageRole.SYSTEM
    timestamp: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def is_user(self) -> bool:
        return self.role == MessageRole.USER

    @property
    def is_assistant(self) -> bool:
        return self.role == MessageRole.ASSISTANT

    def to_dict(self) -> dict[str, Any]:
        return {
            "content": self.content,
            "role": self.role.value,
            "timestamp": self.timestamp.isoformat(),
            "metadata": self.metadata,
        }


@dataclass
class UIConfig:
    """UI configuration."""
    show_timestamps: bool = True
    show_debug: bool = False
    max_history: int = 100
    prompt: str = "> "
    welcome_message: str = "AI Desktop Assistant. Type 'help' for commands, 'quit' to exit."
    use_colors: bool = True
    voice_enabled: bool = False


class BaseUI(ABC):
    """Abstract base class for user interfaces."""

    def __init__(self, config: UIConfig | None = None) -> None:
        self._config = config or UIConfig()
        self._state = UIState.IDLE
        self._history: list[DisplayMessage] = []
        self._on_message: Callable[[str], None] | None = None
        self._on_command: Callable[[str], bool] | None = None

    @property
    def state(self) -> UIState:
        return self._state

    @state.setter
    def state(self, value: UIState) -> None:
        self._state = value

    @property
    def config(self) -> UIConfig:
        return self._config

    @property
    def history(self) -> list[DisplayMessage]:
        return list(self._history)

    def set_message_handler(self, handler: Callable[[str], None]) -> None:
        """Set handler for user messages."""
        self._on_message = handler

    def set_command_handler(self, handler: Callable[[str], bool]) -> None:
        """Set handler for commands. Return True if handled."""
        self._on_command = handler

    @abstractmethod
    def display(self, message: DisplayMessage) -> None:
        """Display a message to the user."""
        ...

    @abstractmethod
    def show_status(self, status: str) -> None:
        """Show a status message."""
        ...

    @abstractmethod
    def get_input(self, prompt: str = "") -> str:
        """Get input from the user."""
        ...

    @abstractmethod
    def run(self) -> None:
        """Start the UI main loop."""
        ...

    @abstractmethod
    def stop(self) -> None:
        """Stop the UI."""
        ...

    def add_to_history(self, message: DisplayMessage) -> None:
        """Add a message to history."""
        self._history.append(message)
        if len(self._history) > self._config.max_history:
            self._history = self._history[-self._config.max_history:]

    def clear_history(self) -> None:
        """Clear message history."""
        self._history.clear()

    def send_message(self, text: str) -> None:
        """Process a user message."""
        if self._on_message:
            self._on_message(text)

    def handle_command(self, command: str) -> bool:
        """Handle a command. Returns True if handled."""
        if self._on_command:
            return self._on_command(command)
        return False

    def __repr__(self) -> str:
        return f"<{self.__class__.__name__} state={self._state.value}>"