"""Developer Assistant and VS Code tools.

* ``vscode`` — open a folder/file (optionally at a line), compare two files,
  list or install extensions, through the VS Code CLI.
* ``dev_overview`` — what a project is: manifests, languages, git state,
  README head.
* ``code_search`` — find text in a project (ripgrep when available).
  Secret files (``.env``, ``secrets.env``, ``*.session``) are never searched.
* ``git_info`` — status / log / diff / branches, read-only.
* ``run_tests`` — detect and run the project's test command (confirmation).

Claude Code lives in :mod:`assistant.tools.claude_code`.
"""
from __future__ import annotations

import fnmatch
import json
import os
import re
from collections import Counter
from pathlib import Path
from typing import Any

from assistant.i18n import tr
from assistant.tools import _proc
from assistant.tools.base import Tool, ToolPermission, ToolResult
from assistant.tools.terminal import blocked as bash_blocked
from assistant.tools.terminal import classify as bash_classify
from assistant.tools.terminal import find_bash

SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "env", "__pycache__", "dist", "build", ".idea",
             ".vscode", ".mypy_cache", ".pytest_cache", ".ruff_cache", "target", ".gradle", ".next",
             "out", "bin", "obj", ".tox", "site-packages", ".egg-info"}
SECRET_GLOBS = (".env", ".env.*", "*.env", "secrets*", "*.session", "*.pem", "*.key", "id_rsa*",
                "credentials*.json", "*.pfx", "*.p12")
LANGS = {".py": "Python", ".js": "JavaScript", ".ts": "TypeScript", ".tsx": "TypeScript", ".jsx": "JavaScript",
         ".java": "Java", ".kt": "Kotlin", ".cs": "C#", ".cpp": "C++", ".cc": "C++", ".c": "C", ".h": "C/C++",
         ".go": "Go", ".rs": "Rust", ".rb": "Ruby", ".php": "PHP", ".swift": "Swift", ".lua": "Lua",
         ".html": "HTML", ".css": "CSS", ".scss": "CSS", ".sql": "SQL", ".sh": "Shell", ".ps1": "PowerShell",
         ".md": "Markdown", ".json": "JSON", ".toml": "TOML", ".yaml": "YAML", ".yml": "YAML", ".vue": "Vue",
         ".dart": "Dart", ".gradle": "Gradle"}
MANIFESTS = ("pyproject.toml", "requirements.txt", "setup.py", "package.json", "Cargo.toml", "go.mod",
             "pom.xml", "build.gradle", "build.gradle.kts", "CMakeLists.txt", "Makefile", "composer.json",
             "Gemfile", "pubspec.yaml", "docker-compose.yml", "Dockerfile")
VSCODE_DIRS = (r"%LocalAppData%\Programs\Microsoft VS Code", r"%ProgramFiles%\Microsoft VS Code")


def find_rg() -> str | None:
    """ripgrep on PATH, or where winget puts it (PATH of running apps may be stale)."""
    found = _proc.find_program("rg")
    if found:
        return found
    base = Path(os.path.expandvars(r"%LocalAppData%\Microsoft\WinGet\Packages"))
    if base.is_dir():
        for exe in sorted(base.glob("BurntSushi.ripgrep*/*/rg.exe"), reverse=True):
            return str(exe)
    return None


def is_secret_file(name: str) -> bool:
    low = name.lower()
    if low in (".env.example", ".env.sample", ".env.template"):
        return False
    return any(fnmatch.fnmatch(low, g) for g in SECRET_GLOBS)


def project_dir(path: str | None) -> Path:
    return _proc.existing_dir(path, default=Path.cwd())


def git(args: list[str], cwd: Path, timeout: float = 20) -> _proc.ProcResult:
    exe = _proc.find_program("git", (r"%ProgramFiles%\Git\cmd\git.exe",))
    if not exe:
        return _proc.ProcResult(127, "", tr("git не найден"))
    return _proc.run([exe, "-c", "core.quotepath=off", "--no-pager", *args], cwd=cwd, timeout=timeout,
                     env=_proc.clean_env({"GIT_TERMINAL_PROMPT": "0", "GIT_PAGER": "cat"}))


def walk_files(root: Path, limit: int = 20000):
    count = 0
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.endswith(".egg-info")]
        for name in filenames:
            yield Path(dirpath) / name
            count += 1
            if count >= limit:
                return


# --- VS Code ----------------------------------------------------------------

def vscode_command() -> list[str] | None:
    """[Code.exe, cli.js] (what code.cmd runs) or a ``code`` on PATH."""
    for base in VSCODE_DIRS:
        root = Path(os.path.expandvars(base))
        cmd = root / "bin" / "code.cmd"
        exe = root / "Code.exe"
        if cmd.is_file() and exe.is_file():
            m = re.search(r"%~dp0\.\.\\(\w+)\\resources\\app\\out\\cli\.js", cmd.read_text(errors="replace"))
            if m:
                cli = root / m.group(1) / "resources" / "app" / "out" / "cli.js"
                if cli.is_file():
                    return [str(exe), str(cli)]
            cli = root / "resources" / "app" / "out" / "cli.js"
            if cli.is_file():
                return [str(exe), str(cli)]
    found = _proc.find_program("code")
    return [found] if found and not found.lower().endswith((".cmd", ".bat")) else None


class VSCodeTool(Tool):
    name = "vscode"
    group = "dev"
    description = ("VS Code: action=open (папка/файл, line — перейти к строке) | diff (path и other) | "
                   "extensions (список) | install (extension id).")
    permission = ToolPermission.LOW
    timeout = 60.0
    parameters = {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["open", "diff", "extensions", "install"]},
            "path": {"type": "string"}, "line": {"type": "integer"}, "other": {"type": "string"},
            "extension": {"type": "string"},
        },
        "required": ["action"],
    }

    def __init__(self, command: list[str] | None = None, runner: Any = None, spawner: Any = None) -> None:
        self._cmd = command
        self._run = runner or _proc.run
        self._spawn = spawner or _proc.spawn

    def permission_for(self, arguments: dict[str, Any]) -> ToolPermission:
        action = arguments.get("action")
        if action == "extensions":
            return ToolPermission.SAFE
        if action == "install":
            return ToolPermission.MEDIUM
        return ToolPermission.LOW

    def risk_note(self, arguments: dict[str, Any]) -> str:
        if arguments.get("action") == "install":
            return tr("Будет установлено расширение VS Code «{0}» из Marketplace.",
                      arguments.get('extension', ''))
        return ""

    def execute(self, **kwargs: Any) -> ToolResult:
        cmd = self._cmd or vscode_command()
        if not cmd:
            return ToolResult.failure(tr("VS Code не найден"), tool_name=self.name)
        env = _proc.clean_env({"ELECTRON_RUN_AS_NODE": "1"}) if len(cmd) == 2 else None
        action = str(kwargs.get("action", "open"))
        if action == "extensions":
            res = self._run([*cmd, "--list-extensions", "--show-versions"], timeout=40, env=env)
            if not res.ok:
                return ToolResult.failure(res.stderr or tr("ошибка VS Code"), tool_name=self.name)
            exts = [line for line in res.stdout.splitlines() if line.strip()]
            return ToolResult.success(data={"extensions": exts, "count": len(exts)}, tool_name=self.name)
        if action == "install":
            ext = str(kwargs.get("extension") or "").strip()
            if not re.fullmatch(r"[A-Za-z0-9][\w-]*\.[\w.-]+(@[\w.-]+)?", ext):
                return ToolResult.failure(tr("Неверный идентификатор расширения (publisher.name)"), tool_name=self.name)
            res = self._run([*cmd, "--install-extension", ext], timeout=120, env=env)
            return (ToolResult.success(data={"installed": ext, "output": res.stdout[-500:]}, tool_name=self.name)
                    if res.ok else ToolResult.failure(res.stderr[-500:] or res.stdout[-500:], tool_name=self.name))
        path = Path(os.path.expandvars(os.path.expanduser(str(kwargs.get("path") or ""))))
        if not str(kwargs.get("path") or "").strip() or not path.exists():
            return ToolResult.failure(tr("Путь не найден: {0}", kwargs.get('path')), tool_name=self.name)
        if action == "diff":
            other = Path(os.path.expanduser(str(kwargs.get("other") or "")))
            if not other.is_file() or not path.is_file():
                return ToolResult.failure(tr("Для diff нужны два существующих файла"), tool_name=self.name)
            argv = [*cmd, "--diff", str(path), str(other)]
        elif action == "open":
            line = kwargs.get("line")
            argv = [*cmd, "--goto", f"{path}:{int(line)}"] if line and path.is_file() else [*cmd, str(path)]
        else:
            return ToolResult.failure(tr("Неизвестное действие {0}", action), tool_name=self.name)
        res = self._run(argv, timeout=30, env=env)
        if not res.ok:
            return ToolResult.failure(res.stderr[-400:] or tr("VS Code вернул ошибку"), tool_name=self.name)
        return ToolResult.success(data={"action": action, "path": str(path)}, tool_name=self.name)


# --- developer assistant ----------------------------------------------------

class DevOverviewTool(Tool):
    name = "dev_overview"
    group = "dev"
    description = "Обзор проекта по пути: языки, манифесты, git-ветка и изменения, начало README."
    permission = ToolPermission.SAFE
    timeout = 30.0
    parameters = {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}

    def execute(self, **kwargs: Any) -> ToolResult:
        try:
            root = project_dir(kwargs.get("path"))
        except ValueError as exc:
            return ToolResult.failure(str(exc), tool_name=self.name)
        langs: Counter[str] = Counter()
        files = 0
        for f in walk_files(root):
            files += 1
            lang = LANGS.get(f.suffix.lower())
            if lang:
                langs[lang] += 1
        data: dict[str, Any] = {
            "path": str(root), "files": files,
            "languages": dict(langs.most_common(8)),
            "manifests": [m for m in MANIFESTS if (root / m).exists()],
            "top_level": sorted(p.name + ("/" if p.is_dir() else "") for p in root.iterdir()
                                if not is_secret_file(p.name))[:40],
        }
        pkg = root / "package.json"
        if pkg.is_file():
            try:
                scripts = json.loads(pkg.read_text(encoding="utf-8")).get("scripts", {})
                data["npm_scripts"] = list(scripts)[:15]
            except (OSError, ValueError):
                pass
        if (root / ".git").exists():
            branch = git(["rev-parse", "--abbrev-ref", "HEAD"], root)
            last = git(["log", "-1", "--format=%h %s (%cr)"], root)
            status = git(["status", "--porcelain"], root)
            data["git"] = {"branch": branch.stdout.strip(), "last_commit": last.stdout.strip(),
                           "changed_files": len([ln for ln in status.stdout.splitlines() if ln.strip()])}
        for name in ("README.md", "README.rst", "README.txt", "README"):
            readme = root / name
            if readme.is_file():
                data["readme"] = readme.read_text(encoding="utf-8", errors="replace")[:800]
                break
        return ToolResult.success(data=data, tool_name=self.name)


class CodeSearchTool(Tool):
    name = "code_search"
    group = "dev"
    description = "Найти текст или regex в файлах проекта (glob — фильтр, напр. *.py). Возвращает файл:строка."
    permission = ToolPermission.SAFE
    timeout = 40.0
    parameters = {
        "type": "object",
        "properties": {"path": {"type": "string"}, "pattern": {"type": "string"},
                       "glob": {"type": "string"}, "regex": {"type": "boolean"}},
        "required": ["path", "pattern"],
    }
    MAX_HITS = 80

    def __init__(self, runner: Any = None, rg: str | None = None) -> None:
        self._run = runner or _proc.run
        self._rg = rg

    def execute(self, **kwargs: Any) -> ToolResult:
        try:
            root = project_dir(kwargs.get("path"))
        except ValueError as exc:
            return ToolResult.failure(str(exc), tool_name=self.name)
        pattern = str(kwargs.get("pattern") or "")
        if not pattern:
            return ToolResult.failure(tr("Пустой шаблон"), tool_name=self.name)
        regex = bool(kwargs.get("regex"))
        glob = str(kwargs.get("glob") or "")
        rg = self._rg if self._rg is not None else find_rg()
        hits = self._ripgrep(rg, root, pattern, glob, regex) if rg else None
        if hits is None:
            try:
                hits = self._python(root, pattern, glob, regex)
            except re.error as exc:
                return ToolResult.failure(tr("Ошибка в regex: {0}", exc), tool_name=self.name)
        return ToolResult.success(data={"matches": hits[: self.MAX_HITS], "total": len(hits),
                                        "truncated": len(hits) > self.MAX_HITS}, tool_name=self.name)

    def _ripgrep(self, rg: str, root: Path, pattern: str, glob: str, regex: bool) -> list[str] | None:
        argv = [rg, "--line-number", "--no-heading", "--color=never", "--max-columns=200", "-S", "--path-separator=/",
                "--max-count=20"]
        if not regex:
            argv.append("--fixed-strings")
        # The user's filter first: in ripgrep a later --glob wins, so the
        # exclusions below cannot be overridden by a glob such as "*.env".
        if glob:
            argv += ["--glob", glob]
        for d in sorted(SKIP_DIRS):
            argv += ["--glob", f"!*{d}" if d.startswith(".egg") else f"!{d}"]
        for g in SECRET_GLOBS:
            argv += ["--glob", f"!{g}"]
        argv += ["--", pattern, "."]
        res = self._run(argv, cwd=root, timeout=30)
        if res.code not in (0, 1):
            return None
        return [line.removeprefix("./").removeprefix(".\\") for line in res.stdout.splitlines()
                if not is_secret_file(Path(line.split(":", 1)[0]).name)][: self.MAX_HITS * 2]

    def _python(self, root: Path, pattern: str, glob: str, regex: bool) -> list[str]:
        rx = re.compile(pattern if regex else re.escape(pattern),
                        0 if any(c.isupper() for c in pattern) else re.I)
        hits: list[str] = []
        for f in walk_files(root, limit=15000):
            if is_secret_file(f.name) or (glob and not fnmatch.fnmatch(f.name, glob)):
                continue
            try:
                if f.stat().st_size > 1_500_000:
                    continue
                with f.open(encoding="utf-8", errors="strict") as fh:
                    for no, line in enumerate(fh, 1):
                        if rx.search(line):
                            hits.append(f"{f.relative_to(root).as_posix()}:{no}:{line.strip()[:200]}")
                            if len(hits) >= self.MAX_HITS * 2:
                                return hits
            except (OSError, UnicodeDecodeError):
                continue
        return hits


class GitInfoTool(Tool):
    name = "git_info"
    group = "dev"
    description = "Git (только чтение): action=status | log | diff (staged=true — индекс) | branches | show (ref)."
    permission = ToolPermission.SAFE
    timeout = 30.0
    parameters = {
        "type": "object",
        "properties": {"path": {"type": "string"},
                       "action": {"type": "string", "enum": ["status", "log", "diff", "branches", "show"]},
                       "ref": {"type": "string"}, "staged": {"type": "boolean"}, "limit": {"type": "integer"}},
        "required": ["path", "action"],
    }

    def execute(self, **kwargs: Any) -> ToolResult:
        try:
            root = project_dir(kwargs.get("path"))
        except ValueError as exc:
            return ToolResult.failure(str(exc), tool_name=self.name)
        action = str(kwargs.get("action", "status"))
        ref = str(kwargs.get("ref") or "")
        if ref and not re.fullmatch(r"[\w./~^@{}-]+", ref):
            return ToolResult.failure(tr("Недопустимая ссылка git"), tool_name=self.name)
        n = max(1, min(int(kwargs.get("limit") or 15), 100))
        args = {
            "status": ["status", "--short", "--branch"],
            "log": ["log", f"-{n}", "--format=%h %ad %an: %s", "--date=short"] + ([ref] if ref else []),
            "diff": ["diff", "--stat", "--patch"] + (["--cached"] if kwargs.get("staged") else [])
                    + ([ref] if ref else []),
            "branches": ["branch", "-a", "-vv"],
            "show": ["show", "--stat", "--patch", ref or "HEAD"],
        }.get(action)
        if args is None:
            return ToolResult.failure(tr("Неизвестное действие {0}", action), tool_name=self.name)
        res = git(args, root)
        if not res.ok:
            return ToolResult.failure(res.stderr.strip()[:500] or "git error", tool_name=self.name)
        return ToolResult.success(data={"action": action, "output": _proc.clip(res.stdout, 10000)},
                                  tool_name=self.name)


def detect_test_command(root: Path) -> list[str] | None:
    venv_py = next((p for p in (root / ".venv" / "Scripts" / "python.exe", root / "venv" / "Scripts" / "python.exe",
                                root / ".venv" / "bin" / "python") if p.is_file()), None)
    if (root / "pyproject.toml").is_file() or (root / "pytest.ini").is_file() or (root / "tests").is_dir() \
            or (root / "setup.cfg").is_file():
        py = str(venv_py) if venv_py else (_proc.find_program("python") or "python")
        return [py, "-m", "pytest", "-q", "--no-header", "-p", "no:cacheprovider"]
    pkg = root / "package.json"
    if pkg.is_file():
        try:
            if "test" in json.loads(pkg.read_text(encoding="utf-8")).get("scripts", {}):
                npm = _proc.find_program("npm.cmd") or _proc.find_program("npm")
                return [npm, "test", "--silent"] if npm else None
        except (OSError, ValueError):
            return None
    if (root / "Cargo.toml").is_file():
        return ["cargo", "test"]
    if (root / "go.mod").is_file():
        return ["go", "test", "./..."]
    return None


class RunTestsTool(Tool):
    name = "run_tests"
    group = "dev"
    description = ("Запустить тесты проекта (автоопределение pytest/npm/cargo/go или command). "
                   "Возвращает итог и конец вывода.")
    permission = ToolPermission.MEDIUM
    timeout = 320.0
    parameters = {
        "type": "object",
        "properties": {"path": {"type": "string"}, "command": {"type": "string", "description": "Своя команда bash"},
                       "target": {"type": "string", "description": "Файл/тест для запуска"}},
        "required": ["path"],
    }

    def __init__(self, runner: Any = None) -> None:
        self._run = runner or _proc.run

    def permission_for(self, arguments: dict[str, Any]) -> ToolPermission:
        if arguments.get("command"):
            level = bash_classify(str(arguments["command"]))[0]
            return ToolPermission.HIGH if level is ToolPermission.HIGH else ToolPermission.MEDIUM
        return ToolPermission.MEDIUM

    def risk_note(self, arguments: dict[str, Any]) -> str:
        cmd = arguments.get("command")
        return (tr("Будет выполнено: {0}", cmd) if cmd else tr("Запуск тестов выполняет код проекта."))

    def blocked_reason(self, arguments: dict[str, Any]) -> str | None:
        reason = bash_blocked(str(arguments.get("command") or ""))
        return tr("команда запрещена политикой безопасности ({0})", reason) if reason else None

    def execute(self, **kwargs: Any) -> ToolResult:
        try:
            root = project_dir(kwargs.get("path"))
        except ValueError as exc:
            return ToolResult.failure(str(exc), tool_name=self.name)
        command = str(kwargs.get("command") or "").strip()
        if command:
            if bash_blocked(command):
                return ToolResult.failure(tr("Команда запрещена"), tool_name=self.name)
            bash = find_bash()
            if not bash:
                return ToolResult.failure(tr("Git Bash не найден"), tool_name=self.name)
            argv = [bash, "-c", command]
        else:
            argv = detect_test_command(root)
            if not argv:
                return ToolResult.failure(tr("Не удалось определить, как запускать тесты; укажите command"),
                                          tool_name=self.name)
            target = str(kwargs.get("target") or "").strip()
            if target:
                if target.startswith("-"):
                    return ToolResult.failure(tr("target не может быть опцией"), tool_name=self.name)
                argv = [*argv, target]
        res = self._run(argv, cwd=root, timeout=300)
        out = (res.stdout + ("\n" + res.stderr if res.stderr.strip() else "")).strip()
        lines = out.splitlines()
        summary = next((ln for ln in reversed(lines) if re.search(r"passed|failed|error|ok|FAIL|tests?", ln)), "")
        data = {"command": " ".join(Path(a).name if i == 0 else a for i, a in enumerate(argv)),
                "exit_code": res.code, "passed": res.ok, "summary": summary.strip()[:300],
                "tail": _proc.clip("\n".join(lines[-80:]), 6000), "timed_out": res.timed_out}
        return ToolResult.success(data=data, tool_name=self.name)


def register_dev_tools(registry: Any, session: Any = None) -> None:
    for tool in (VSCodeTool(), DevOverviewTool(), CodeSearchTool(), GitInfoTool(), RunTestsTool()):
        registry.register(tool)
    from assistant.tools.claude_code import register_claude_code_tools

    register_claude_code_tools(registry, session)
