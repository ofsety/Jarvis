"""Claude Code integration: list a project's sessions and continue them.

Claude Code keeps each conversation as
``~/.claude/projects/<encoded project path>/<session id>.jsonl``. Jarvis
reads only the titles and the first prompt of those files to list them,
and talks to Claude Code exclusively through its documented CLI:

    claude -p "<prompt>" --output-format json --permission-mode plan|acceptEdits
           [--resume <session id> | --continue] [--fork-session]

No keystrokes are typed into terminal windows. ``plan`` mode is read-only
(Claude Code may read and propose, not change); ``edit`` mode lets it edit
files in the project and is HIGH risk. Shell commands that Claude Code
would want to run are not pre-approved in either mode.
"""
from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any

from assistant.i18n import tr
from assistant.tools import _proc
from assistant.tools.base import Tool, ToolPermission, ToolResult

CLAUDE_CANDIDATES = (r"~\.local\bin\claude.exe", r"%AppData%\npm\claude.cmd")
MODES = {"plan": "plan", "edit": "acceptEdits"}
_SESSION_ID = re.compile(r"^[0-9a-fA-F-]{8,64}$")


def find_claude() -> str | None:
    return _proc.find_program("claude", CLAUDE_CANDIDATES)


def claude_home() -> Path:
    return Path.home() / ".claude"


def encode_project(path: Path | str) -> str:
    """Claude Code's folder name for a project path (non-alphanumerics -> '-')."""
    return re.sub(r"[^A-Za-z0-9]", "-", str(path))


def sessions_dir(project: Path, home: Path | None = None) -> Path | None:
    base = (home or claude_home()) / "projects"
    want = encode_project(project).lower()
    if not base.is_dir():
        return None
    dirs = [d for d in base.iterdir() if d.is_dir()]
    for d in dirs:
        if d.name.lower() == want:
            return d
    if len(want) > 200:  # very long paths are truncated (plus a hash suffix) by Claude Code
        for d in dirs:
            if len(d.name) > 200 and d.name.lower()[:200] == want[:200]:
                return d
    return None


def _text_of(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(c.get("text", "") for c in content if isinstance(c, dict) and c.get("type") == "text")
    return ""


def session_info(path: Path) -> dict[str, Any]:
    """Title, first prompt and size of one session file (reads head and tail only)."""
    info: dict[str, Any] = {"id": path.stem, "modified": datetime.fromtimestamp(path.stat().st_mtime)
                            .strftime("%Y-%m-%d %H:%M"), "size_kb": path.stat().st_size // 1024}
    title = ""
    first = ""
    with path.open("rb") as fh:
        for _ in range(400):
            raw = fh.readline()
            if not raw:
                break
            try:
                d = json.loads(raw)
            except ValueError:
                continue
            if d.get("type") in ("custom-title", "ai-title", "summary"):
                title = d.get("customTitle") or d.get("aiTitle") or d.get("summary") or title
            if not first and d.get("type") == "user" and not d.get("isSidechain"):
                text = _text_of((d.get("message") or {}).get("content")).strip()
                text = re.sub(r"<[^>]+>", " ", text)
                if text and not text.startswith("Caveat:"):
                    first = " ".join(text.split())[:160]
        size = path.stat().st_size
        fh.seek(max(0, size - 400_000))
        for raw in fh.read().splitlines():
            if b"title" not in raw and b'"summary"' not in raw:
                continue
            try:
                d = json.loads(raw)
            except ValueError:
                continue
            if d.get("type") == "custom-title" and d.get("customTitle"):
                title = d["customTitle"]
            elif d.get("type") in ("ai-title", "summary") and not title.startswith("!"):
                title = d.get("aiTitle") or d.get("summary") or title
    info["title"] = title[:120]
    info["first_prompt"] = first
    return info


def list_sessions(project: Path, limit: int = 10, home: Path | None = None) -> list[dict[str, Any]]:
    d = sessions_dir(project, home)
    if d is None:
        return []
    files = sorted(d.glob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)[:limit]
    out = []
    for f in files:
        try:
            out.append(session_info(f))
        except OSError:
            continue
    return out


class ClaudeSessionsTool(Tool):
    name = "claude_sessions"
    group = "dev"
    description = "Список сессий Claude Code проекта (id, название, дата) — чтобы продолжить нужную."
    permission = ToolPermission.SAFE
    timeout = 20.0
    parameters = {"type": "object", "properties": {"project": {"type": "string"}}, "required": ["project"]}

    def __init__(self, home: Path | None = None) -> None:
        self._home = home

    def execute(self, **kwargs: Any) -> ToolResult:
        try:
            root = _proc.existing_dir(kwargs.get("project"), default=Path.cwd())
        except ValueError as exc:
            return ToolResult.failure(str(exc), tool_name=self.name)
        sessions = list_sessions(root, home=self._home)
        return ToolResult.success(data={"project": str(root), "sessions": sessions,
                                        "note": "" if sessions else tr("У проекта нет сессий Claude Code")},
                                  tool_name=self.name)


class ClaudeCodeTool(Tool):
    name = "claude_code"
    group = "dev"
    description = ("Поручить задачу Claude Code (CLI) в папке проекта и получить его ответ. prompt пиши сам по "
                   "просьбе пользователя как полное самостоятельное задание: цель, контекст (файлы, ошибки, что "
                   "уже известно из разговора), ограничения, что вернуть в ответе. session: id | last | new. "
                   "mode: plan (только чтение и план, по умолчанию) | edit (вносит правки).")
    permission = ToolPermission.MEDIUM
    timeout = 900.0
    parameters = {
        "type": "object",
        "properties": {
            "project": {"type": "string"},
            "prompt": {"type": "string", "description": "Полное задание для Claude Code, составленное тобой"},
            "session": {"type": "string", "description": "id | last | new (по умолчанию last)"},
            "mode": {"type": "string", "enum": ["plan", "edit"]},
            "fork": {"type": "boolean", "description": "Продолжить в копии сессии"},
        },
        "required": ["project", "prompt"],
    }

    def __init__(self, runner: Any = None, claude: str | None = None, home: Path | None = None,
                 limit_s: float = 840.0) -> None:
        self._run = runner or _proc.run
        self._claude = claude
        self._home = home
        self._limit = limit_s

    def permission_for(self, arguments: dict[str, Any]) -> ToolPermission:
        return ToolPermission.HIGH if arguments.get("mode") == "edit" else ToolPermission.MEDIUM

    def risk_note(self, arguments: dict[str, Any]) -> str:
        project = arguments.get("project", "")
        session = arguments.get("session") or "last"
        head = tr("Проект: {0}\nСессия: {1}\nЗадача: {2}",
                  project, session, str(arguments.get('prompt', ''))[:400])
        if arguments.get("mode") == "edit":
            return head + tr("\nClaude Code сможет изменять файлы проекта.")
        return head + tr("\nРежим plan: только чтение, без изменений.")

    def confirm_phrase(self, arguments: dict[str, Any]) -> str:
        name = Path(str(arguments.get("project", ""))).name or tr("проекта")
        if arguments.get("mode") == "edit":
            return tr("Даём Claude Code менять файлы в проекте {0}?", name)
        return tr("Отдаём задачу Claude Code в проекте {0}?", name)

    def build_argv(self, claude: str, prompt: str, session: str, mode: str, fork: bool) -> list[str]:
        argv = [claude, "-p", prompt, "--output-format", "json", "--permission-mode", MODES[mode]]
        if session == "last":
            argv.append("--continue")
        elif session != "new":
            argv += ["--resume", session]
        if fork and session != "new":
            argv.append("--fork-session")
        return argv

    def execute(self, **kwargs: Any) -> ToolResult:
        try:
            root = _proc.existing_dir(kwargs.get("project"), default=Path.cwd())
        except ValueError as exc:
            return ToolResult.failure(str(exc), tool_name=self.name)
        prompt = str(kwargs.get("prompt") or "").strip()
        if not prompt:
            return ToolResult.failure(tr("Пустая задача"), tool_name=self.name)
        mode = str(kwargs.get("mode") or "plan")
        if mode not in MODES:
            return ToolResult.failure(tr("mode: plan или edit"), tool_name=self.name)
        session = str(kwargs.get("session") or "last").strip()
        if session not in ("last", "new"):
            if not _SESSION_ID.match(session):
                return ToolResult.failure(tr("Неверный id сессии"), tool_name=self.name)
            d = sessions_dir(root, self._home)
            if d is None or not (d / f"{session}.jsonl").is_file():
                return ToolResult.failure(tr("Сессия не найдена в этом проекте (см. claude_sessions)"),
                                          tool_name=self.name)
        elif session == "last" and not list_sessions(root, limit=1, home=self._home):
            session = "new"
        claude = self._claude or find_claude()
        if not claude:
            return ToolResult.failure(tr("Claude Code CLI не найден"), tool_name=self.name)
        argv = self.build_argv(claude, prompt, session, mode, bool(kwargs.get("fork")))
        # Claude Code's own credentials (if set as variables) must reach it.
        import os
        keep = {k: v for k, v in os.environ.items() if k.startswith(("ANTHROPIC_", "CLAUDE_"))}
        res = self._run(argv, cwd=root, timeout=self._limit, stdin="", env=_proc.clean_env(keep))
        if res.timed_out:
            return ToolResult.failure(tr("Claude Code не ответил за {0} с", int(self._limit)), tool_name=self.name)
        try:
            payload = json.loads(res.stdout.strip().splitlines()[-1]) if res.stdout.strip() else {}
        except (ValueError, IndexError):
            payload = {}
        if not payload:
            return ToolResult.failure((res.stderr or res.stdout or tr("нет ответа")).strip()[:600], tool_name=self.name)
        if payload.get("is_error"):
            return ToolResult.failure(str(payload.get("result") or payload.get("subtype") or tr("ошибка"))[:600],
                                      tool_name=self.name)
        data = {"answer": _proc.clip(str(payload.get("result") or ""), 8000),
                "session_id": payload.get("session_id"), "mode": mode, "resumed": session,
                "turns": payload.get("num_turns"), "duration_s": round((payload.get("duration_ms") or 0) / 1000),
                "denied": [d.get("tool_name") for d in payload.get("permission_denials") or []][:10]}
        return ToolResult.success(data=data, tool_name=self.name)


class ClaudeTerminalTool(Tool):
    """Interactive Claude Code in a visible Git Bash window, started with the prompt.

    The prompt is passed as the CLI's first argument (``claude "<prompt>"``),
    read from a temp file so quotes and new lines survive; no keystrokes are
    typed into the window. Claude Code then asks the user about edits in
    that window as usual (or accepts edits with mode=edit).
    """

    name = "claude_code_terminal"
    group = "dev"
    description = ("Открыть видимый терминал Git Bash в папке (project) и запустить в нём Claude Code с "
                   "заданием: prompt — текст, или from_clipboard=true — промпт из буфера обмена (например, "
                   "скопированный из ChatGPT). mode: default (Claude спрашивает разрешения в окне) | plan | edit "
                   "(сам принимает правки). Для фоновой задачи с ответом в чат — claude_code.")
    permission = ToolPermission.MEDIUM
    timeout = 20.0
    parameters = {"type": "object", "properties": {
        "project": {"type": "string"}, "prompt": {"type": "string"},
        "from_clipboard": {"type": "boolean"},
        "mode": {"type": "string", "enum": ["default", "plan", "edit"]}}, "required": ["project"]}

    def __init__(self, spawner: Any = None, claude: str | None = None, git_bash: str | None = None,
                 clipboard: Any = None, prompt_dir: Path | None = None) -> None:
        self._spawn = spawner or _proc.spawn
        self._claude = claude
        self._git_bash = git_bash
        self._clipboard = clipboard
        self._prompt_dir = prompt_dir

    def permission_for(self, arguments: dict[str, Any]) -> ToolPermission:
        return ToolPermission.HIGH if arguments.get("mode") == "edit" else ToolPermission.MEDIUM

    def risk_note(self, arguments: dict[str, Any]) -> str:
        source = tr("из буфера обмена") if arguments.get("from_clipboard") else str(arguments.get("prompt", ""))[:400]
        note = tr('Папка: {0}\nЗадание: {1}', arguments.get('project', ''), source)
        if arguments.get("mode") == "edit":
            note += tr("\nClaude Code будет сам принимать правки файлов.")
        return note

    def confirm_phrase(self, arguments: dict[str, Any]) -> str:
        name = Path(str(arguments.get("project", ""))).name or tr("папке")
        if arguments.get("mode") == "edit":
            return tr("Запускаем Claude Code в {0} с правом менять файлы?", name)
        return tr("Запускаем Claude Code в {0} с этим заданием?", name)

    def _prompt(self, arguments: dict[str, Any]) -> str:
        if arguments.get("from_clipboard"):
            from assistant.tools.clipboard import clipboard_text

            return clipboard_text(self._clipboard)
        return str(arguments.get("prompt") or "")

    def execute(self, **kwargs: Any) -> ToolResult:
        import tempfile
        import uuid

        from assistant.tools.terminal import GIT_BASH_CANDIDATES

        try:
            cwd = _proc.existing_dir(kwargs.get("project"))
        except ValueError as exc:
            return ToolResult.failure(str(exc), tool_name=self.name)
        prompt = self._prompt(kwargs).strip()
        if not prompt:
            return ToolResult.failure(tr("Пустое задание (буфер обмена пуст?)"), tool_name=self.name)
        claude = self._claude or find_claude()
        bash = self._git_bash or _proc.find_program("git-bash", GIT_BASH_CANDIDATES)
        if not claude or not bash:
            return ToolResult.failure(tr("Не найден ") + ("Claude Code" if not claude else "Git Bash"), tool_name=self.name)
        folder = self._prompt_dir or Path(tempfile.gettempdir()) / "jarvis-claude-prompts"
        folder.mkdir(parents=True, exist_ok=True)
        prompt_file = folder / f"prompt-{uuid.uuid4().hex[:8]}.md"
        prompt_file.write_text(prompt, encoding="utf-8")
        mode = str(kwargs.get("mode") or "default")
        flags = {"plan": " --permission-mode plan", "edit": " --permission-mode acceptEdits"}.get(mode, "")
        exe = Path(claude).as_posix()
        script = f"\"{exe}\"{flags} \"$(cat '{prompt_file.as_posix()}')\"; exec bash -l"
        pid = self._spawn([bash, f"--cd={cwd}", "-c", script], cwd=cwd)
        data: dict[str, Any] = {"opened": True, "project": str(cwd), "mode": mode, "pid": pid,
                                "prompt_chars": len(prompt)}
        if not claude_knows_folder(cwd):
            # Claude Code's own safety question; Jarvis does not answer it for the user
            data["note"] = (tr("Новая папка: Claude Code сначала спросит, доверять ли ей — скажи пользователю выбрать "
                               "«Yes, I trust this folder» (стрелка вниз, Enter), после этого задание пойдёт само"))
        return ToolResult.success(data=data, tool_name=self.name)


def claude_knows_folder(folder: Path | str, home: Path | None = None) -> bool:
    """Claude Code has worked in ``folder`` before (so it will not ask whether to trust it)."""
    import re

    key = re.sub(r"[^A-Za-z0-9]", "-", str(folder)).lower()
    root = (home or Path.home()) / ".claude" / "projects"
    try:
        return any(p.name.lower() == key for p in root.iterdir())
    except OSError:
        return False


def register_claude_code_tools(registry: Any, session: Any = None) -> None:
    registry.register(ClaudeSessionsTool())
    registry.register(ClaudeCodeTool())
    registry.register(ClaudeTerminalTool())
