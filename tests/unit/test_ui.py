"""Unit tests for UI subsystem."""
from __future__ import annotations


import pytest

from assistant.ui.base import (
    DisplayMessage,
    MessageRole,
    UIConfig,
    UIState,
)
from assistant.ui.console import ConsoleUI, Colors


class TestDisplayMessage:
    def test_creation(self) -> None:
        msg = DisplayMessage(content="Hello", role=MessageRole.USER)
        assert msg.content == "Hello"
        assert msg.role == MessageRole.USER
        assert msg.is_user is True
        assert msg.is_assistant is False

    def test_to_dict(self) -> None:
        msg = DisplayMessage(content="Test", role=MessageRole.ASSISTANT)
        d = msg.to_dict()
        assert d["content"] == "Test"
        assert d["role"] == "assistant"


class TestUIConfig:
    def test_defaults(self) -> None:
        config = UIConfig()
        assert config.show_timestamps is True
        assert config.prompt == "> "
        assert config.voice_enabled is False

    def test_custom(self) -> None:
        config = UIConfig(prompt="$ ", voice_enabled=True)
        assert config.prompt == "$ "
        assert config.voice_enabled is True


class TestConsoleUI:
    def test_creation(self) -> None:
        ui = ConsoleUI()
        assert ui.state == UIState.IDLE

    def test_display(self, capsys: pytest.CaptureFixture) -> None:
        ui = ConsoleUI()
        msg = DisplayMessage(content="Hello", role=MessageRole.ASSISTANT)
        ui.display(msg)

        captured = capsys.readouterr()
        assert "Hello" in captured.out
        assert len(ui.history) == 1

    def test_show_status(self, capsys: pytest.CaptureFixture) -> None:
        ui = ConsoleUI()
        ui.show_status("Testing")

        captured = capsys.readouterr()
        assert "Testing" in captured.out

    def test_is_command(self) -> None:
        ui = ConsoleUI()
        assert ui._is_command("/help") is True
        assert ui._is_command("!cmd") is True
        assert ui._is_command("hello") is False

    def test_history_limit(self) -> None:
        config = UIConfig(max_history=3)
        ui = ConsoleUI(config)

        for i in range(5):
            msg = DisplayMessage(content=f"Message {i}")
            ui.add_to_history(msg)

        assert len(ui.history) == 3
        assert ui.history[0].content == "Message 2"

    def test_clear_history(self) -> None:
        ui = ConsoleUI()
        ui.add_to_history(DisplayMessage(content="Test"))
        assert len(ui.history) == 1

        ui.clear_history()
        assert len(ui.history) == 0

    def test_set_message_handler(self) -> None:
        ui = ConsoleUI()
        received = []

        def handler(text: str) -> None:
            received.append(text)

        ui.set_message_handler(handler)
        ui.send_message("hello")
        assert received == ["hello"]

    def test_set_command_handler(self) -> None:
        ui = ConsoleUI()

        def handler(cmd: str) -> bool:
            return cmd == "/help"

        ui.set_command_handler(handler)
        assert ui.handle_command("/help") is True
        assert ui.handle_command("/unknown") is False


class TestColors:
    def test_color_codes(self) -> None:
        assert Colors.RED == "\033[91m"
        assert Colors.GREEN == "\033[92m"
        assert Colors.RESET == "\033[0m"