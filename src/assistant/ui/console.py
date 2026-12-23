"""Console-based text UI."""
from __future__ import annotations

import logging
import sys
import threading

from assistant.ui.base import BaseUI, DisplayMessage, MessageRole, UIConfig, UIState

logger = logging.getLogger(__name__)


class Colors:
    RESET = "\033[0m"
    BOLD = "\033[1m"
    DIM = "\033[2m"
    RED = "\033[91m"
    GREEN = "\033[92m"
    YELLOW = "\033[93m"
    BLUE = "\033[94m"
    MAGENTA = "\033[95m"
    CYAN = "\033[96m"


class ConsoleUI(BaseUI):
    """Text-based console user interface."""

    def __init__(self, config: UIConfig | None = None) -> None:
        super().__init__(config)
        self._running = False
        self._lock = threading.Lock()
        self._use_colors = self._config.use_colors and self._supports_colors()

    @staticmethod
    def _supports_colors() -> bool:
        if sys.platform == "win32":
            try:
                import ctypes
                kernel32 = ctypes.windll.kernel32
                kernel32.SetConsoleMode(kernel32.GetStdHandle(-11), 7)
                return True
            except Exception:
                return False
        return hasattr(sys.stdout, "isatty") and sys.stdout.isatty()

    def display(self, message: DisplayMessage) -> None:
        with self._lock:
            self.add_to_history(message)
            formatted = self._format_message(message)
            print(formatted)

    def show_status(self, status: str) -> None:
        with self._lock:
            if self._use_colors:
                print(f"{Colors.DIM}[{status}]{Colors.RESET}")
            else:
                print(f"[{status}]")

    def get_input(self, prompt: str = "") -> str:
        p = prompt or self._config.prompt
        try:
            return input(p).strip()
        except (EOFError, KeyboardInterrupt):
            return ""

    def run(self) -> None:
        self._running = True
        self.state = UIState.IDLE
        self._print_welcome()

        while self._running:
            try:
                self.state = UIState.WAITING_INPUT
                user_input = self.get_input()

                if not user_input:
                    continue

                if self._is_command(user_input):
                    if self.handle_command(user_input):
                        continue

                self.send_message(user_input)

            except KeyboardInterrupt:
                print("\n")
                self._handle_quit()
            except EOFError:
                self._handle_quit()

    def stop(self) -> None:
        self._running = False
        self.state = UIState.IDLE

    def _is_command(self, text: str) -> bool:
        return text.startswith("/") or text.startswith("!")

    def _handle_quit(self) -> None:
        if self.handle_command("/quit"):
            return
        self.stop()

    def _print_welcome(self) -> None:
        msg = self._config.welcome_message
        if self._use_colors:
            print(f"{Colors.BOLD}{Colors.CYAN}{msg}{Colors.RESET}")
        else:
            print(msg)
        print()

    def _format_message(self, message: DisplayMessage) -> str:
        parts = []

        if self._config.show_timestamps:
            ts = message.timestamp.strftime("%H:%M:%S")
            if self._use_colors:
                parts.append(f"{Colors.DIM}{ts}{Colors.RESET}")
            else:
                parts.append(ts)

        role_prefix = self._get_role_prefix(message.role)
        content = message.content

        if self._use_colors:
            color = self._get_role_color(message.role)
            parts.append(f"{color}{role_prefix}{content}{Colors.RESET}")
        else:
            parts.append(f"{role_prefix}{content}")

        return " ".join(parts)

    def _get_role_prefix(self, role: MessageRole) -> str:
        prefixes = {
            MessageRole.USER: "You: ",
            MessageRole.ASSISTANT: "Assistant: ",
            MessageRole.SYSTEM: "",
            MessageRole.TOOL: "[Tool] ",
            MessageRole.ERROR: "[Error] ",
        }
        return prefixes.get(role, "")

    def _get_role_color(self, role: MessageRole) -> str:
        colors = {
            MessageRole.USER: Colors.GREEN,
            MessageRole.ASSISTANT: Colors.BLUE,
            MessageRole.SYSTEM: Colors.DIM,
            MessageRole.TOOL: Colors.MAGENTA,
            MessageRole.ERROR: Colors.RED,
        }
        return colors.get(role, "")

    def show_tool_call(self, tool_name: str, arguments: str) -> None:
        msg = DisplayMessage(
            content=f"Calling {tool_name}({arguments})",
            role=MessageRole.TOOL,
        )
        self.display(msg)

    def show_help(self) -> None:
        help_text = """
Available commands:
  /help          - Show this help
  /quit          - Exit the assistant
  /clear         - Clear conversation history
  /history       - Show conversation history
  /status        - Show system status
  /debug         - Toggle debug mode
"""
        print(help_text)