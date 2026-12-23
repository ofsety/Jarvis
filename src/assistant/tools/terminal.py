"""Git Bash terminal: run commands with per-command risk classification.

* Read-only commands (``ls``, ``cat``, ``git status`` ...) run silently.
* Commands that change things ask for confirmation (MEDIUM), destructive or
  outward-facing ones (``rm -r``, ``git push``, ``kill``) are HIGH with a
  plain-language warning.
* A short list of catastrophic patterns (``rm -rf /``, ``mkfs``, a fork
  bomb, ``curl … | sh``) and anything touching the secrets file is refused
  outright, without asking.

Commands run in ``bash -c`` with a sanitized environment (no API keys), in
a given working folder, with a timeout and captured output. Interactive
programs are not supported; :class:`OpenTerminalTool` opens a visible Git
Bash window for those.
"""
from __future__ import annotations

import re
import shlex
from pathlib import Path
from typing import Any

from assistant.i18n import tr
from assistant.tools import _proc
from assistant.tools.base import Tool, ToolPermission, ToolResult

BASH_CANDIDATES = (
    r"%ProgramFiles%\Git\bin\bash.exe",
    r"%ProgramW6432%\Git\bin\bash.exe",
    r"%LocalAppData%\Programs\Git\bin\bash.exe",
)
GIT_BASH_CANDIDATES = (
    r"%ProgramFiles%\Git\git-bash.exe",
    r"%ProgramW6432%\Git\git-bash.exe",
    r"%LocalAppData%\Programs\Git\git-bash.exe",
)


def find_bash() -> str | None:
    found = _proc.find_program("bash", BASH_CANDIDATES)
    # C:\Windows\System32\bash.exe is WSL, not Git Bash.
    if found and "system32" in found.lower():
        return None
    return found


# --- classification ---------------------------------------------------------

READ_ONLY = {
    "ls", "dir", "cat", "head", "tail", "less", "more", "pwd", "echo", "printf", "grep", "egrep",
    "fgrep", "rg", "find", "wc", "which", "type", "whereis", "du", "df", "date", "whoami", "uname",
    "hostname", "tree", "file", "stat", "sort", "uniq", "cut", "diff", "cmp", "basename", "dirname",
    "realpath", "readlink", "true", "false", "test", "[", "nproc", "uptime", "id", "md5sum",
    "sha1sum", "sha256sum", "column", "tr", "awk", "jq", "ps", "cal", "seq", "sleep",
}
VERSION_ONLY = {"python", "python3", "py", "node", "npm", "pip", "pip3", "java", "go", "cargo",
                "rustc", "dotnet", "gcc", "code", "claude", "docker", "make", "cmake"}
GIT_READ = {"status", "log", "diff", "show", "rev-parse", "blame", "ls-files", "describe",
            "shortlog", "grep", "reflog", "ls-remote", "whatchanged", "cat-file", "count-objects"}
HIGH_WORDS = {
    "rm": "удаляет файлы безвозвратно (мимо корзины)",
    "rmdir": "удаляет папки",
    "shred": "безвозвратно затирает файлы",
    "kill": "завершает процессы",
    "killall": "завершает процессы",
    "pkill": "завершает процессы",
    "taskkill": "завершает процессы",
    "shutdown": "выключает или перезагружает компьютер",
    "reboot": "перезагружает компьютер",
    "chown": "меняет владельца файлов",
    "sudo": "выполнение с повышенными правами",
    "runas": "выполнение с повышенными правами",
    "ssh": "подключение к удалённому компьютеру",
    "scp": "передача файлов на другой компьютер",
    "reg": "изменение реестра Windows",
    "regedit": "изменение реестра Windows",
    "sc": "управление службами Windows",
    "net": "изменение сетевых/учётных настроек Windows",
    "netsh": "изменение сетевых настроек",
    "schtasks": "планировщик заданий Windows",
    "powershell": "произвольный PowerShell-код",
    "pwsh": "произвольный PowerShell-код",
    "cmd": "произвольная команда cmd",
    "dd": "низкоуровневая запись данных",
    "truncate": "обрезает файлы",
}
GIT_HIGH = {
    "push": "отправляет коммиты на удалённый сервер",
    "reset": "может потерять незакоммиченные изменения",
    "clean": "удаляет неотслеживаемые файлы",
    "rebase": "переписывает историю коммитов",
    "filter-branch": "переписывает историю",
}

BLOCKED_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\brm\s+(-[a-zA-Z]*\s+)*(-[a-zA-Z]*[rR][a-zA-Z]*|--recursive)\b[^;&|]*"
                r"(\s|^)(/|/\*|~|~/|\$HOME|/c|/c/|[a-zA-Z]:[\\/]?|\*|\.|\.\.)(\s|$|;|&|\|)"),
     "рекурсивное удаление корня диска, домашней или текущей папки целиком"),
    (re.compile(r"--no-preserve-root"), "удаление корня файловой системы"),
    (re.compile(r"\bmkfs(\.\w+)?\b|\bformat(\.com)?\s+[a-zA-Z]:"), "форматирование диска"),
    (re.compile(r"\bdd\b[^;&|]*\bof=/dev/(sd|nvme|hd|disk|physicaldrive)", re.I), "запись поверх диска"),
    (re.compile(r">\s*/dev/(sd|nvme|hd)[a-z]"), "запись поверх диска"),
    (re.compile(r":\s*\(\s*\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;\s*:"), "fork-бомба"),
    (re.compile(r"\b(curl|wget|iwr|invoke-webrequest)\b[^|;&]*\|\s*(sudo\s+)?(ba|z|da)?sh\b", re.I),
     "выполнение скрипта, скачанного из интернета, без проверки"),
    (re.compile(r"\b(curl|wget)\b[^|;&]*\|\s*(python|python3|perl|ruby|node)\b", re.I),
     "выполнение скрипта, скачанного из интернета, без проверки"),
    (re.compile(r"\b(vssadmin|wbadmin)\b.*\bdelete\b", re.I), "удаление теневых копий/резервных копий"),
    (re.compile(r"\bbcdedit\b|\bdiskpart\b|\bcipher\s+/w", re.I), "изменение загрузчика или разметки дисков"),
    (re.compile(r"secrets\.env|telegram\.session|\.config/jarvis/secrets|\\jarvis\\secrets", re.I),
     "доступ к файлу секретов Jarvis запрещён"),
)

_SPLIT = re.compile(r"\|\||&&|[;|\n]|(?<![<>&])&(?![>&])")
_REDIRECT = re.compile(r"(?<![0-9&])>>?|[0-9]>>?(?!&)")
_SAFE_REDIRECT = re.compile(r"\s(2|1)?>\s*/dev/null|\s2>&1|\s&>\s*/dev/null")


def _words(segment: str) -> list[str]:
    try:
        return shlex.split(segment, posix=True)
    except ValueError:
        return segment.split()


def classify(command: str) -> tuple[ToolPermission, str]:
    """Risk of a bash command line and the reason shown to the user."""
    cmd = command.strip()
    if not cmd:
        return ToolPermission.SAFE, ""
    notes: list[str] = []
    level = ToolPermission.SAFE

    def bump(new: ToolPermission, note: str = "") -> None:
        nonlocal level
        order = [ToolPermission.SAFE, ToolPermission.LOW, ToolPermission.MEDIUM, ToolPermission.HIGH]
        if order.index(new) > order.index(level):
            level = new
        if note and note not in notes:
            notes.append(note)

    if "$(" in cmd or "`" in cmd or "<(" in cmd or "eval " in cmd:
        bump(ToolPermission.MEDIUM, tr("команда содержит подстановку, её результат заранее неизвестен"))
    if _REDIRECT.search(_SAFE_REDIRECT.sub(" ", " " + cmd)):
        bump(ToolPermission.MEDIUM, tr("вывод записывается в файл (файл может быть перезаписан)"))

    for segment in _SPLIT.split(cmd):
        words = _words(segment.strip())
        while words and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", words[0]):
            words = words[1:]  # VAR=value prefix
        if not words:
            continue
        prog = Path(words[0]).name.lower().removesuffix(".exe")
        args = words[1:]
        if prog in ("xargs", "nohup", "time", "env", "exec", "nice", "timeout", "watch"):
            bump(ToolPermission.MEDIUM, tr("«{0}» запускает другую команду", prog))
            inner = [a for a in args if not a.startswith("-")]
            if inner:
                prog = Path(inner[0]).name.lower()
        if prog == "git":
            sub = next((a for a in args if not a.startswith("-")), "")
            if sub in GIT_READ or (sub == "branch" and not {"-d", "-D", "-m", "-M", "--delete"} & set(args)) \
                    or (sub == "remote" and (not args[1:] or args[1:] == ["-v"])) \
                    or (sub == "stash" and "list" in args) or (sub == "tag" and len(args) == 1) \
                    or (sub == "config" and ("--get" in args or "--list" in args or "-l" in args)):
                continue
            if sub in GIT_HIGH:
                bump(ToolPermission.HIGH, f"git {sub}: {tr(GIT_HIGH[sub])}")
            elif sub == "checkout" and ("--" in args or "." in args):
                bump(ToolPermission.HIGH, tr("git checkout: незакоммиченные изменения будут потеряны"))
            elif sub == "branch":
                bump(ToolPermission.HIGH, tr("git branch -d/-D: удаление ветки"))
            elif "--force" in args or "-f" in args:
                bump(ToolPermission.HIGH, tr("git {0} с --force", sub))
            else:
                bump(ToolPermission.MEDIUM, tr("git {0} изменяет репозиторий", sub))
            continue
        if prog in HIGH_WORDS:
            bump(ToolPermission.HIGH, f"{prog}: {tr(HIGH_WORDS[prog])}")
            continue
        if prog == "find" and {"-delete", "-exec", "-execdir", "-ok"} & set(args):
            bump(ToolPermission.HIGH, tr("find с -delete/-exec изменяет или удаляет файлы"))
            continue
        if prog in ("sed", "perl") and any(a.startswith("-i") for a in args):
            bump(ToolPermission.MEDIUM, tr("{0} -i редактирует файлы на месте", prog))
            continue
        if prog in READ_ONLY:
            continue
        if prog in VERSION_ONLY and args and all(a in ("--version", "-V", "version", "-v") for a in args):
            continue
        if prog in ("curl", "wget") and not ({"-X", "-d", "--data", "-F", "--form", "-T", "--upload-file",
                                              "-o", "-O", "--output"} & set(args)):
            bump(ToolPermission.LOW)
            continue
        if prog in ("pip", "pip3", "npm", "pnpm", "yarn", "cargo", "winget", "choco", "scoop") and \
                {"install", "uninstall", "remove", "add", "publish", "update", "upgrade"} & set(args):
            bump(ToolPermission.HIGH if {"uninstall", "remove", "publish"} & set(args) else ToolPermission.MEDIUM,
                 tr("{0}: установка/удаление пакетов", prog))
            continue
        if prog in ("mv", "cp", "mkdir", "touch", "ln", "tar", "unzip", "zip", "7z"):
            bump(ToolPermission.MEDIUM, tr("{0} создаёт или перезаписывает файлы", prog))
            continue
        bump(ToolPermission.MEDIUM, tr("«{0}» может изменять файлы или систему", prog))
    return level, "; ".join(notes)


def blocked(command: str) -> str | None:
    for pattern, reason in BLOCKED_PATTERNS:
        if pattern.search(command):
            return tr(reason)
    return None


# --- tools ------------------------------------------------------------------

class BashRunTool(Tool):
    name = "bash_run"
    group = "terminal"
    description = (
        "Выполнить команду в Git Bash (неинтерактивно) в папке cwd и вернуть вывод. "
        "Чтение (ls, cat, grep, git status/log/diff) выполняется сразу; изменения требуют подтверждения."
    )
    permission = ToolPermission.MEDIUM
    timeout = 130.0
    parameters = {
        "type": "object",
        "properties": {
            "command": {"type": "string", "description": "Команда bash"},
            "cwd": {"type": "string", "description": "Рабочая папка (по умолчанию домашняя)"},
            "timeout_s": {"type": "integer", "description": "Лимит времени, сек (≤120)"},
        },
        "required": ["command"],
    }

    def __init__(self, bash_path: str | None = None, runner: Any = None) -> None:
        self._bash = bash_path
        self._run = runner or _proc.run

    def permission_for(self, arguments: dict[str, Any]) -> ToolPermission:
        return classify(str(arguments.get("command", "")))[0]

    def risk_note(self, arguments: dict[str, Any]) -> str:
        level, note = classify(str(arguments.get("command", "")))
        cwd = arguments.get("cwd") or "~"
        return tr('$ {0}\n(папка: {1})', arguments.get('command', ''), cwd) + (f"\n{note}" if note else "")

    def confirm_phrase(self, arguments: dict[str, Any]) -> str:
        command = str(arguments.get("command", ""))
        _, note = classify(command)
        short = command if len(command) <= 60 else command[:57] + "…"
        return tr("Запускаем в терминале «{0}»? ", short) + (tr("Внимание: {0}.", note.split(';')[0]) if note else "")

    def blocked_reason(self, arguments: dict[str, Any]) -> str | None:
        reason = blocked(str(arguments.get("command", "")))
        return tr("команда запрещена политикой безопасности ({0})", reason) if reason else None

    def execute(self, **kwargs: Any) -> ToolResult:
        command = str(kwargs.get("command", "")).strip()
        if not command:
            return ToolResult.failure(tr("Пустая команда"), tool_name=self.name)
        reason = blocked(command)
        if reason:
            return ToolResult.failure(tr("Команда запрещена: {0}", reason), tool_name=self.name)
        bash = self._bash or find_bash()
        if not bash:
            return ToolResult.failure(tr("Git Bash не найден (установите Git for Windows)"), tool_name=self.name)
        try:
            cwd = _proc.existing_dir(kwargs.get("cwd"))
        except ValueError as exc:
            return ToolResult.failure(str(exc), tool_name=self.name)
        limit = max(1, min(int(kwargs.get("timeout_s") or 60), 120))
        res = self._run([bash, "-c", command], cwd=cwd, timeout=limit,
                        env=_proc.clean_env({"CHERE_INVOKING": "1", "TERM": "dumb"}))
        data = {"command": command, "cwd": str(cwd), **res.as_dict()}
        if res.timed_out:
            return ToolResult.failure(tr("Команда не завершилась за {0} с", limit), tool_name=self.name)
        return ToolResult.success(data=data, tool_name=self.name)


class OpenTerminalTool(Tool):
    name = "open_terminal"
    group = "terminal"
    description = "Открыть видимое окно Git Bash в указанной папке (для интерактивной работы пользователя)."
    permission = ToolPermission.LOW
    timeout = 10.0
    parameters = {
        "type": "object",
        "properties": {"cwd": {"type": "string", "description": "Папка"}},
        "required": [],
    }

    def __init__(self, spawner: Any = None) -> None:
        self._spawn = spawner or _proc.spawn

    def execute(self, **kwargs: Any) -> ToolResult:
        try:
            cwd = _proc.existing_dir(kwargs.get("cwd"))
        except ValueError as exc:
            return ToolResult.failure(str(exc), tool_name=self.name)
        exe = _proc.find_program("git-bash", GIT_BASH_CANDIDATES)
        if not exe:
            return ToolResult.failure(tr("git-bash.exe не найден"), tool_name=self.name)
        pid = self._spawn([exe, f"--cd={cwd}"], cwd=cwd)
        return ToolResult.success(data={"opened": True, "cwd": str(cwd), "pid": pid}, tool_name=self.name)


def register_terminal_tools(registry: Any, session: Any = None) -> None:
    registry.register(BashRunTool())
    registry.register(OpenTerminalTool())
