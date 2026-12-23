"""User Interface subsystem.

Provides abstractions and implementations for user interaction.
Supports text-based console UI with extensibility for GUI.
"""
from __future__ import annotations

from assistant.ui.base import (
    BaseUI,
    UIConfig,
    UIState,
    MessageRole,
    DisplayMessage,
)
from assistant.ui.console import ConsoleUI

__all__ = [
    # Base
    "BaseUI",
    "UIConfig",
    "UIState",
    "MessageRole",
    "DisplayMessage",
    # Console
    "ConsoleUI",
]