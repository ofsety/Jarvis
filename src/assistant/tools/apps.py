"""App Manager: find, open and close applications; list and arrange windows.

Applications are found in the Start Menu (``.lnk`` shortcuts of the user
and of all users) plus a few built-in Windows programs with Russian
aliases ("блокнот", "калькулятор"). A name that matches several apps
equally well is never guessed: the candidates are returned instead.

Closing is graceful by default (``WM_CLOSE`` to the app's windows, so the
app can offer to save); ``force`` kills the process and is HIGH risk.
System processes and Jarvis itself cannot be closed.
"""
from __future__ import annotations

import difflib
import logging
import os
import re
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from assistant.i18n import tr
from assistant.tools.base import Tool, ToolPermission, ToolResult

logger = logging.getLogger(__name__)

BUILTIN_APPS: dict[str, str] = {
    "блокнот": "notepad.exe", "notepad": "notepad.exe",
    "калькулятор": "calc.exe", "calculator": "calc.exe",
    "проводник": "explorer.exe", "explorer": "explorer.exe",
    "paint": "mspaint.exe", "пэйнт": "mspaint.exe",
    "диспетчер задач": "taskmgr.exe", "task manager": "taskmgr.exe",
    "панель управления": "control.exe", "control panel": "control.exe",
    "параметры": "ms-settings:", "настройки windows": "ms-settings:", "settings": "ms-settings:",
    "командная строка": "cmd.exe", "cmd": "cmd.exe",
    "ножницы": "snippingtool.exe", "snipping tool": "snippingtool.exe",
    "bloc de notas": "notepad.exe", "calculadora": "calc.exe", "explorador de archivos": "explorer.exe",
    "explorador": "explorer.exe", "administrador de tareas": "taskmgr.exe", "panel de control": "control.exe",
    "configuración": "ms-settings:", "ajustes": "ms-settings:", "símbolo del sistema": "cmd.exe",
    "recortes": "snippingtool.exe",
}
#: Spoken aliases -> Start Menu shortcut names.
ALIASES: dict[str, str] = {
    "хром": "google chrome", "chrome": "google chrome", "гугл хром": "google chrome", "браузер": "google chrome",
    "телеграм": "telegram", "телеграмм": "telegram", "telegram": "telegram",
    "вс код": "visual studio code", "вскод": "visual studio code", "vscode": "visual studio code",
    "vs code": "visual studio code", "код": "visual studio code",
    "дискорд": "discord", "гит баш": "git bash", "терминал": "git bash", "git bash": "git bash",
    "эдж": "microsoft edge", "edge": "microsoft edge", "павершелл": "windows powershell",
    "powershell": "windows powershell", "олама": "ollama", "navegador": "google chrome", "terminal": "git bash",
}
_SKIP = re.compile(r"uninstall|удал|desinstal|readme|help|справк|ayuda|documentation|website|license|release notes|"
                   r"what's new|manual|faq|\bdocs\b", re.I)
PROTECTED = {"system", "registry", "smss.exe", "csrss.exe", "wininit.exe", "winlogon.exe",
             "services.exe", "lsass.exe", "svchost.exe", "dwm.exe", "fontdrvhost.exe",
             "sihost.exe", "ctfmon.exe", "memcompression", "secure system", "lsaiso.exe",
             "audiodg.exe", "spoolsv.exe", "msmpeng.exe"}


def _norm(text: str) -> str:
    text = text.lower().replace("ё", "е")
    text = re.sub(r"\.(lnk|exe|url)$", "", text.strip())
    return re.sub(r"[\s_\-.()]+", " ", text).strip()


@dataclass
class AppEntry:
    name: str
    target: str  # .lnk path, exe name, or a URI (ms-settings:)
    source: str  # "start_menu" | "builtin"

    @property
    def key(self) -> str:
        return _norm(self.name)


def start_menu_dirs() -> list[Path]:
    dirs = []
    for base in (os.environ.get("APPDATA"), os.environ.get("ProgramData")):
        if base:
            dirs.append(Path(base) / "Microsoft" / "Windows" / "Start Menu" / "Programs")
    return dirs


class AppCatalog:
    """Name -> launch target, rebuilt at most once a minute."""

    def __init__(self, dirs: list[Path] | None = None, ttl: float = 60.0) -> None:
        self._dirs = dirs
        self._ttl = ttl
        self._entries: list[AppEntry] = []
        self._loaded_at = 0.0

    def entries(self) -> list[AppEntry]:
        if not self._entries or time.monotonic() - self._loaded_at > self._ttl:
            self._entries = self._scan()
            self._loaded_at = time.monotonic()
        return self._entries

    def _scan(self) -> list[AppEntry]:
        found: dict[str, AppEntry] = {}
        for d in self._dirs if self._dirs is not None else start_menu_dirs():
            if not d.is_dir():
                continue
            for lnk in d.rglob("*.lnk"):
                if _SKIP.search(lnk.stem) or "startup" in (p.lower() for p in lnk.parts):
                    continue
                entry = AppEntry(lnk.stem, str(lnk), "start_menu")
                found.setdefault(entry.key, entry)
        for alias, exe in BUILTIN_APPS.items():
            found.setdefault(_norm(alias), AppEntry(alias, exe, "builtin"))
        return sorted(found.values(), key=lambda e: e.key)

    def resolve(self, name: str) -> tuple[AppEntry | None, list[AppEntry]]:
        """(the match, []) or (None, candidates). Never picks among equals."""
        query = _norm(name)
        if not query:
            return None, []
        query = ALIASES.get(query, query)
        entries = self.entries()
        exact = [e for e in entries if e.key == query]
        if len(exact) == 1:
            return exact[0], []
        prefix = [e for e in entries if e.key.startswith(query + " ") or e.key.startswith(query)]
        if len(prefix) == 1:
            return prefix[0], []
        if len(prefix) > 1:
            # "telegram" -> "Telegram" and "Telegram Desktop": the shortest wins
            # only when it is a whole-word match; otherwise ask.
            words = [e for e in prefix if e.key.split()[0] == query.split()[0]]
            shortest = min(words or prefix, key=lambda e: len(e.key))
            if words and all(e.key.startswith(shortest.key) for e in words):
                return shortest, []
            return None, prefix[:8]
        contains = [e for e in entries if query in e.key]
        if len(contains) == 1:
            return contains[0], []
        if contains:
            return None, contains[:8]
        close = difflib.get_close_matches(query, [e.key for e in entries], n=5, cutoff=0.72)
        cands = [e for e in entries if e.key in close]
        if len(cands) == 1 and difflib.SequenceMatcher(None, query, cands[0].key).ratio() >= 0.85:
            return cands[0], []
        return None, cands


def shortcut_target(lnk: str) -> str:
    """Executable a ``.lnk`` points to ("" if unknown)."""
    if not lnk.lower().endswith(".lnk"):
        return lnk
    try:
        import win32com.client  # type: ignore

        return str(win32com.client.Dispatch("WScript.Shell").CreateShortcut(lnk).TargetPath or "")
    except Exception:
        return ""


# --- windows ----------------------------------------------------------------

@dataclass
class WindowInfo:
    hwnd: int
    title: str
    pid: int
    process: str
    state: str = "normal"  # normal | minimized | maximized

    def as_dict(self) -> dict[str, Any]:
        return {"hwnd": self.hwnd, "title": self.title, "pid": self.pid,
                "process": self.process, "state": self.state}


class WinApi:
    """Thin pywin32 layer (replaced by a fake in tests)."""

    def windows(self) -> list[WindowInfo]:
        import ctypes

        import psutil
        import win32con
        import win32gui
        import win32process

        out: list[WindowInfo] = []
        dwm = ctypes.windll.dwmapi if sys.platform == "win32" else None

        def cloaked(hwnd: int) -> bool:
            if dwm is None:
                return False
            value = ctypes.c_int(0)
            dwm.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(value), ctypes.sizeof(value))
            return bool(value.value)

        def visit(hwnd: int, _: Any) -> bool:
            if not win32gui.IsWindowVisible(hwnd) or win32gui.GetWindow(hwnd, win32con.GW_OWNER):
                return True
            title = win32gui.GetWindowText(hwnd)
            ex = win32gui.GetWindowLong(hwnd, win32con.GWL_EXSTYLE)
            if not title or ex & win32con.WS_EX_TOOLWINDOW or cloaked(hwnd):
                return True
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            try:
                pname = psutil.Process(pid).name()
            except Exception:
                pname = "?"
            placement = win32gui.GetWindowPlacement(hwnd)[1]
            state = {win32con.SW_SHOWMINIMIZED: "minimized",
                     win32con.SW_SHOWMAXIMIZED: "maximized"}.get(placement, "normal")
            out.append(WindowInfo(hwnd, title, pid, pname, state))
            return True

        win32gui.EnumWindows(visit, None)
        return out

    def post_close(self, hwnd: int) -> None:
        import win32con
        import win32gui

        win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)

    def show(self, hwnd: int, action: str) -> None:
        import win32con
        import win32gui

        cmd = {"minimize": win32con.SW_MINIMIZE, "maximize": win32con.SW_MAXIMIZE,
               "restore": win32con.SW_RESTORE}[action]
        win32gui.ShowWindow(hwnd, cmd)

    def focus(self, hwnd: int) -> bool:
        import win32con
        import win32gui

        if win32gui.IsIconic(hwnd):
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        try:
            win32gui.SetForegroundWindow(hwnd)
        except Exception:
            # Windows may refuse focus stealing; flash the taskbar button instead.
            win32gui.FlashWindow(hwnd, True)
            return False
        return win32gui.GetForegroundWindow() == hwnd


def _match_windows(windows: list[WindowInfo], query: str) -> list[WindowInfo]:
    q = _norm(query)
    q = ALIASES.get(q, q)
    by_title = [w for w in windows if q in _norm(w.title)]
    by_proc = [w for w in windows if q and q.split()[0] in _norm(w.process)]
    return by_title or by_proc


# --- tools ------------------------------------------------------------------

class AppListTool(Tool):
    name = "app_list"
    group = "apps"
    description = "Список установленных приложений (меню Пуск); query фильтрует по названию."
    permission = ToolPermission.SAFE
    parameters = {"type": "object", "properties": {"query": {"type": "string"}}, "required": []}

    def __init__(self, catalog: AppCatalog) -> None:
        self.catalog = catalog

    def execute(self, **kwargs: Any) -> ToolResult:
        q = _norm(str(kwargs.get("query") or ""))
        names = [e.name for e in self.catalog.entries() if not q or q in e.key]
        return ToolResult.success(data={"apps": names[:80], "total": len(names)}, tool_name=self.name)


class AppOpenTool(Tool):
    name = "app_open"
    group = "apps"
    description = "Запустить приложение по названию («блокнот», «Telegram», «VS Code»)."
    permission = ToolPermission.LOW
    timeout = 15.0
    parameters = {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]}

    def __init__(self, catalog: AppCatalog, starter: Callable[[str], Any] | None = None) -> None:
        self.catalog = catalog
        self._startfile = starter or getattr(os, "startfile", None)

    def execute(self, **kwargs: Any) -> ToolResult:
        name = str(kwargs.get("name", ""))
        entry, cands = self.catalog.resolve(name)
        if entry is None:
            if cands:
                return ToolResult.failure(
                    tr("Несколько подходящих приложений: {0}. Уточните.", ', '.join((c.name for c in cands))),
                    tool_name=self.name)
            return ToolResult.failure(tr("Приложение «{0}» не найдено", name), tool_name=self.name)
        try:
            if self._startfile is None:
                return ToolResult.failure(tr("Запуск ярлыков доступен только в Windows"), tool_name=self.name)
            # ShellExecute of a .lnk / exe in System32 / URI; no shell string involved.
            self._startfile(entry.target)
        except OSError as exc:
            return ToolResult.failure(tr("Не удалось запустить {0}: {1}", entry.name, exc), tool_name=self.name)
        return ToolResult.success(data={"opened": entry.name}, tool_name=self.name)


class AppCloseTool(Tool):
    name = "app_close"
    group = "apps"
    description = ("Закрыть приложение (мягко, с предложением сохранить). force=true — принудительно "
                   "завершить процесс.")
    permission = ToolPermission.LOW
    timeout = 20.0
    parameters = {
        "type": "object",
        "properties": {"name": {"type": "string", "description": "Название приложения или процесса"},
                       "force": {"type": "boolean"}},
        "required": ["name"],
    }

    def __init__(self, catalog: AppCatalog, win: WinApi | None = None, processes: Callable[[], list] | None = None,
                 wait_s: float = 3.0) -> None:
        self.catalog = catalog
        self.win = win or WinApi()
        self._processes = processes or self._psutil_processes
        self._wait = wait_s

    @staticmethod
    def _psutil_processes() -> list:
        import psutil

        return list(psutil.process_iter(["pid", "name", "exe"]))

    def permission_for(self, arguments: dict[str, Any]) -> ToolPermission:
        return ToolPermission.HIGH if arguments.get("force") else ToolPermission.LOW

    def risk_note(self, arguments: dict[str, Any]) -> str:
        if arguments.get("force"):
            return tr("Принудительное завершение: несохранённые данные будут потеряны.")
        return ""

    def confirm_phrase(self, arguments: dict[str, Any]) -> str:
        return tr("Закрываем {0} принудительно? Несохранённое пропадёт.",
                  arguments.get('name', tr("приложение")))

    def _exe_names(self, name: str) -> set[str]:
        entry, _ = self.catalog.resolve(name)
        names: set[str] = set()
        if entry is not None:
            target = shortcut_target(entry.target) if entry.source == "start_menu" else entry.target
            if target.lower().endswith(".exe"):
                names.add(Path(target).name.lower())
        raw = name.strip().lower()
        names.add(raw if raw.endswith(".exe") else raw + ".exe")
        return names

    def blocked_reason(self, arguments: dict[str, Any]) -> str | None:
        names = self._exe_names(str(arguments.get("name", "")))
        if names & PROTECTED:
            return tr("системный процесс Windows закрывать нельзя")
        return None

    def execute(self, **kwargs: Any) -> ToolResult:
        name = str(kwargs.get("name", ""))
        names = self._exe_names(name)
        if names & PROTECTED:
            return ToolResult.failure(tr("Системный процесс закрывать нельзя"), tool_name=self.name)
        own = {os.getpid(), os.getppid()}
        procs = [p for p in self._processes()
                 if (p.info.get("name") or "").lower() in names and p.info["pid"] not in own]
        if not procs:
            return ToolResult.failure(tr("Запущенное приложение «{0}» не найдено", name), tool_name=self.name)
        pids = {p.info["pid"] for p in procs}
        if kwargs.get("force"):
            for p in procs:
                try:
                    p.kill()
                except Exception as exc:
                    logger.info("kill %s failed: %s", p.info["pid"], exc)
            return ToolResult.success(data={"killed": sorted(pids)}, tool_name=self.name)
        windows = [w for w in self.win.windows() if w.pid in pids]
        if not windows:
            return ToolResult.failure(tr("У приложения нет окон; закрыть мягко нельзя (можно force=true)"),
                                      tool_name=self.name)
        for w in windows:
            self.win.post_close(w.hwnd)
        deadline = time.monotonic() + self._wait
        alive = pids
        while time.monotonic() < deadline:
            alive = {p.info["pid"] for p in procs if _alive(p)}
            if not alive:
                break
            time.sleep(0.2)
        data = {"closed_windows": len(windows), "still_running": sorted(alive)}
        if alive:
            data["note"] = tr("Приложение ещё работает (возможно, ждёт ответа «Сохранить?»).")
        return ToolResult.success(data=data, tool_name=self.name)


def _alive(proc: Any) -> bool:
    try:
        return bool(proc.is_running())
    except Exception:
        return False


class WindowControlTool(Tool):
    name = "window_control"
    group = "apps"
    description = "Окна: action=list (список) | focus | minimize | maximize | restore для окна по части заголовка."
    permission = ToolPermission.LOW
    parameters = {
        "type": "object",
        "properties": {"action": {"type": "string", "enum": ["list", "focus", "minimize", "maximize", "restore"]},
                       "title": {"type": "string", "description": "Часть заголовка или название приложения"}},
        "required": ["action"],
    }

    def __init__(self, win: WinApi | None = None) -> None:
        self.win = win or WinApi()

    def permission_for(self, arguments: dict[str, Any]) -> ToolPermission:
        return ToolPermission.SAFE if arguments.get("action") == "list" else ToolPermission.LOW

    def execute(self, **kwargs: Any) -> ToolResult:
        action = str(kwargs.get("action", "list"))
        windows = self.win.windows()
        if action == "list":
            return ToolResult.success(data={"windows": [w.as_dict() for w in windows[:40]]}, tool_name=self.name)
        if action not in ("focus", "minimize", "maximize", "restore"):
            return ToolResult.failure(tr("Неизвестное действие {0}", action), tool_name=self.name)
        title = str(kwargs.get("title") or "")
        found = _match_windows(windows, title) if title else []
        if not found:
            return ToolResult.failure(tr("Окно «{0}» не найдено", title), tool_name=self.name)
        if len(found) > 1 and len({w.pid for w in found}) > 1:
            return ToolResult.failure(tr("Подходит несколько окон: ") + "; ".join(w.title for w in found[:6]),
                                      tool_name=self.name)
        target = found[0]
        if action == "focus":
            ok = self.win.focus(target.hwnd)
            data = {"window": target.title, "focused": ok}
            if not ok:
                data["note"] = tr("Windows не разрешила перевести фокус; кнопка окна мигает на панели задач.")
            return ToolResult.success(data=data, tool_name=self.name)
        self.win.show(target.hwnd, action)
        return ToolResult.success(data={"window": target.title, "action": action}, tool_name=self.name)


def register_app_tools(registry: Any, session: Any = None) -> None:
    catalog = AppCatalog()
    win = WinApi()
    for tool in (AppListTool(catalog), AppOpenTool(catalog), AppCloseTool(catalog, win), WindowControlTool(win)):
        registry.register(tool)
