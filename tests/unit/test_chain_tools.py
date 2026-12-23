"""Clipboard, web chats and Claude Code in a terminal: the «ChatGPT → prompt → Claude Code» chain."""

from __future__ import annotations

import struct
from pathlib import Path

from assistant.tools.base import ToolPermission
from assistant.tools.claude_code import ClaudeTerminalTool
from assistant.tools.clipboard import ClipboardTool, dropfiles
from assistant.tools.webchat import SITES, WebChatTool


class Clip:
    def __init__(self, text: str = "") -> None:
        self.data: dict = {"text": text} if text else {}
        self.files: list = []

    def read(self):
        return dict(self.data)

    def copy_text(self, text):
        self.data = {"text": text}

    def copy_files(self, paths):
        self.files = list(paths)
        self.data = {"files": [str(p) for p in paths]}


def test_clipboard_text_and_files(tmp_path) -> None:
    clip = Clip()
    tool = ClipboardTool(clip)
    assert tool.permission_for({"action": "read"}) is ToolPermission.MEDIUM
    assert tool.execute(action="copy_text", text="промпт").data == {"copied_chars": 6}
    assert tool.execute(action="read").data["text"] == "промпт"
    f = tmp_path / "отчёт.pdf"
    f.write_bytes(b"%PDF")
    assert tool.execute(action="copy_files", paths=[str(f)]).data == {"copied_files": ["отчёт.pdf"]}
    assert not tool.execute(action="copy_files", paths=[str(tmp_path / "нет.txt")]).is_success


def test_clipboard_read_hides_keys() -> None:
    res = ClipboardTool(Clip("ключ gsk_abcdefghijklmnop123 и текст")).execute(action="read")
    assert "gsk_abcdefghijklmnop123" not in res.data["text"] and "текст" in res.data["text"]


def test_dropfiles_layout() -> None:
    data = dropfiles([Path(r"C:\a.txt"), Path(r"C:\б.txt")])
    assert struct.unpack("<IiiII", data[:20]) == (20, 0, 0, 0, 1)
    assert data[20:].decode("utf-16-le") == "C:\\a.txt\0C:\\б.txt\0\0"


class ChatPage:
    """A fake chat page: the answer appears two polls after sending."""

    def __init__(self) -> None:
        self.inserted, self.clicked, self.polls, self.sent = [], [], 0, False

    def evaluate(self, js):
        if "sels =>" in js and "for (const s of sels) { const e" in js:  # _first
            if "stop-button" in js:
                return None
            return SITES["chatgpt"].inputs[0] if "prompt-textarea" in js else SITES["chatgpt"].send[0]
        if "codes" in js:
            if not self.sent:
                return {"count": 0, "text": "", "codes": []}
            self.polls += 1
            text = "Вот промпт:\n```\nСделай CLI для заметок\n```" if self.polls > 1 else "Вот"
            return {"count": 1, "text": text, "codes": ["Сделай CLI для заметок"] if self.polls > 1 else []}
        return None

    def insert_text(self, sel, text, replace=False):
        self.inserted.append(text)
        return True

    def click(self, sel):
        self.clicked.append(sel)
        self.sent = True
        return True

    def press_enter(self):
        self.sent = True

    def show(self):
        pass


class Driver:
    def __init__(self, page) -> None:
        self._page = page

    def page(self, url, match):
        return self._page


def test_web_chat_send_wait_and_copy_code(monkeypatch) -> None:
    monkeypatch.setattr("assistant.tools.webchat.time.sleep", lambda s: None)
    page, clip = ChatPage(), Clip()
    tool = WebChatTool(Driver(page), clip, wait_s=5)
    assert tool.permission_for({"action": "send"}) is ToolPermission.MEDIUM
    res = tool.execute(action="send", text="Напиши промпт для Claude Code: CLI для заметок")
    assert res.is_success and "Сделай CLI" in res.data["reply"] and res.data["code_blocks"] == 1
    assert page.inserted == ["Напиши промпт для Claude Code: CLI для заметок"]
    res = tool.execute(action="copy", part="code")
    assert res.is_success and clip.data["text"] == "Сделай CLI для заметок"


def test_web_chat_without_input_asks_to_log_in() -> None:
    class Empty(ChatPage):
        def evaluate(self, js):
            if "codes" in js:
                return {"count": 0, "text": "", "codes": []}
            return None

    res = WebChatTool(Driver(Empty()), Clip(), wait_s=1).execute(action="send", text="привет")
    assert not res.is_success and "войти" in res.error


def test_claude_in_a_terminal_with_the_copied_prompt(tmp_path) -> None:
    spawned = []
    project = tmp_path / "notes-cli"
    project.mkdir()
    tool = ClaudeTerminalTool(spawner=lambda argv, cwd=None: spawned.append((argv, cwd)) or 42,
                              claude=r"C:\Users\me\.local\bin\claude.exe", git_bash=r"C:\Git\git-bash.exe",
                              clipboard=Clip('Сделай CLI для заметок, "с кавычками"\nи строками'),
                              prompt_dir=tmp_path / "prompts")
    assert tool.permission_for({}) is ToolPermission.MEDIUM
    assert tool.permission_for({"mode": "edit"}) is ToolPermission.HIGH
    res = tool.execute(project=str(project), from_clipboard=True)
    assert res.is_success and res.data["pid"] == 42
    argv, cwd = spawned[0]
    assert argv[0] == r"C:\Git\git-bash.exe" and argv[1] == f"--cd={project}" and argv[2] == "-c"
    assert argv[3].startswith('"C:/Users/me/.local/bin/claude.exe" "$(cat ') and argv[3].endswith("exec bash -l")
    prompt_file = next((tmp_path / "prompts").iterdir())
    assert prompt_file.read_text(encoding="utf-8") == 'Сделай CLI для заметок, "с кавычками"\nи строками'


def test_claude_terminal_empty_clipboard(tmp_path) -> None:
    tool = ClaudeTerminalTool(spawner=lambda *a, **k: 1, claude="c", git_bash="g", clipboard=Clip())
    assert not tool.execute(project=str(tmp_path), from_clipboard=True).is_success


def test_chain_words_select_the_tools() -> None:
    from assistant.tools.selection import select_groups

    assert {"webchat"} <= select_groups("открой чат gpt")
    assert {"clipboard"} <= select_groups("скопируй этот промпт")
    assert {"dev"} <= select_groups("открой там claude code и отправь промпт")


def test_claude_knows_folder(tmp_path) -> None:
    from assistant.tools.claude_code import claude_knows_folder

    (tmp_path / ".claude" / "projects" / "C--Users-me-OneDrive--------------Idea").mkdir(parents=True)
    assert claude_knows_folder(r"c:\Users\me\OneDrive\Рабочий стол\Idea", home=tmp_path)
    assert not claude_knows_folder(r"C:\Users\me\Новая папка", home=tmp_path)

