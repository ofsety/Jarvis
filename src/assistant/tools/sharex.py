"""ShareX: screenshots, screen recording, pinning and editing pictures.

Driven by its documented command line (getsharex.com/docs/command-line-
arguments): a second start hands the action over to the running copy, so no
keys are pressed. After a capture ShareX saves the file and copies it to the
clipboard; Jarvis waits for that file and knows its path, so «сделай скриншот
и скинь на телефон» works. Uploading to the internet is a separate action
that always asks first.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Callable

from assistant.i18n import tr
from assistant.tools import _proc, lan
from assistant.tools.base import Tool, ToolPermission, ToolResult, running_cancel_event

CANDIDATES = (r"%ProgramFiles%\ShareX\ShareX.exe", r"%LOCALAPPDATA%\Programs\ShareX\ShareX.exe")
#: action -> (ShareX action, seconds to wait for the new file; 0 = nothing to wait for)
ACTIONS: dict[str, tuple[str, float]] = {
    "region": ("RectangleRegion", 60), "window": ("ActiveWindow", 20), "screen": ("ActiveMonitor", 20),
    "all_screens": ("PrintScreen", 20), "last_region": ("LastRegion", 20), "scrolling": ("ScrollingCapture", 0),
    "record": ("ScreenRecorder", 0), "record_gif": ("ScreenRecorderGIF", 0),
    "record_stop": ("StopScreenRecording", 45), "record_pause": ("PauseScreenRecording", 0),
    "record_cancel": ("AbortScreenRecording", 0), "scan_qr": ("QRCodeScanRegion", 0),
    "pin": ("PinToScreen", 0), "unpin_all": ("PinToScreenCloseAll", 0),
    "edit": ("ImageEditor", 0), "beautify": ("ImageBeautifier", 0), "upload": ("FileUpload", 0),
}
#: Actions on a file; without one the latest capture is taken.
WITH_FILE = {"pin", "edit", "beautify", "upload"}
NOTES = {
    "record": "Пользователь выделяет область мышью, запись идёт до «останови запись» (record_stop).",
    "record_gif": "Пользователь выделяет область мышью, запись идёт до «останови запись» (record_stop).",
    "scrolling": "Пользователь выбирает окно в ShareX, дальше снимок прокруткой делается сам.",
    "scan_qr": "Пользователь выделяет QR-код мышью, результат покажет ShareX.",
    "upload": "Ссылка появится в буфере обмена, когда загрузка закончится.",
}


def documents() -> Path:
    from assistant.app import known_folders

    return Path(known_folders().get("Документы") or Path.home() / "Documents")


def screenshots_dir(base: Path | None = None) -> Path:
    base = base or documents() / "ShareX"
    try:
        config = json.loads((base / "ApplicationConfig.json").read_text(encoding="utf-8-sig"))
        if config.get("UseCustomScreenshotsPath") and config.get("CustomScreenshotsPath"):
            return Path(os.path.expandvars(config["CustomScreenshotsPath"]))
    except (OSError, ValueError, AttributeError):
        pass
    return base / "Screenshots"


def newest(folder: Path, since: float = 0.0) -> Path | None:
    """The latest capture that is completely written."""
    best: tuple[float, Path] | None = None
    if not folder.is_dir():
        return None
    for root, _dirs, names in os.walk(folder):
        for name in names:
            path = Path(root) / name
            try:
                stat = path.stat()
            except OSError:
                continue
            if stat.st_size and stat.st_mtime >= since and (best is None or stat.st_mtime > best[0]):
                best = (stat.st_mtime, path)
    return best[1] if best else None


class ShareXTool(Tool):
    name = "sharex"
    group = "screen"
    description = (
        "Скриншоты и запись экрана (ShareX). Снимок сохраняется в файл и копируется в буфер; в ответе путь. region — "
        "пользователь выделяет область, window — активное окно, screen — экран, all_screens, last_region, scrolling "
        "— длинная страница; record / record_gif — запись видео или GIF, record_stop, record_pause, record_cancel; "
        "latest — путь последнего снимка; pin — закрепить картинку поверх окон, unpin_all; edit — открыть в "
        "редакторе, beautify; scan_qr — QR-код на экране; upload — загрузить в интернет и получить ссылку (только "
        "по прямой просьбе). file — картинка для pin/edit/beautify/upload, без него берётся последний снимок. Чтобы "
        "самому увидеть экран, нужен screen_look.")
    permission = ToolPermission.LOW
    timeout = 80.0
    parameters = {"type": "object", "properties": {
        "action": {"type": "string", "enum": [*ACTIONS, "latest"]}, "file": {"type": "string"}},
        "required": ["action"]}

    def __init__(self, spawner: Callable[..., int] | None = None, folder: Path | None = None,
                 exe: str | None = None) -> None:
        self._spawn = spawner or _proc.spawn
        self._folder = folder
        self._exe = exe

    def permission_for(self, arguments: dict[str, Any]) -> ToolPermission:
        action = arguments.get("action")
        if action == "latest":
            return ToolPermission.SAFE
        return ToolPermission.HIGH if action == "upload" else ToolPermission.LOW

    def risk_note(self, arguments: dict[str, Any]) -> str:
        if arguments.get("action") != "upload":
            return ""
        file = arguments.get("file") or newest(self.folder) or tr("последний снимок")
        return tr('{0}\nФайл попадёт в интернет: его увидит любой, у кого есть ссылка.', file)

    def confirm_phrase(self, arguments: dict[str, Any]) -> str:
        return tr("Загружаю снимок в интернет, его увидит любой со ссылкой. Точно?")

    @property
    def folder(self) -> Path:
        return self._folder or screenshots_dir()

    def execute(self, **kwargs: Any) -> ToolResult:
        action = str(kwargs.get("action") or "")
        if action == "latest":
            path = newest(self.folder)
            return (ToolResult.success({"file": str(path)}, tool_name=self.name) if path else
                    ToolResult.failure(tr("Снимков ещё нет"), tool_name=self.name))
        if action not in ACTIONS:
            return ToolResult.failure(tr("Неизвестное действие {0}", action), tool_name=self.name)
        exe = self._exe or _proc.find_program("ShareX", CANDIDATES)
        if exe is None:
            return ToolResult.failure(tr("ShareX не установлен (winget install ShareX.ShareX)"), tool_name=self.name)
        command, wait = ACTIONS[action]
        argv = [exe, "-silent", f"-{command}"]
        if action in WITH_FILE:
            files, problem = lan.local_files(kwargs.get("file") or None)
            if problem:
                return ToolResult.failure(problem, tool_name=self.name)
            path = files[0] if files else newest(self.folder)
            if path is None:
                return ToolResult.failure(tr("Нет ни файла, ни последнего снимка"), tool_name=self.name)
            argv.append(str(path))
        started = time.time()
        self._spawn(argv, cwd=os.path.dirname(exe))
        if not wait:
            return ToolResult.success({"started": action, **({"note": tr(NOTES[action])} if action in NOTES else {})},
                                      tool_name=self.name)
        path = self._wait(started - 1, wait)
        if path is None:
            why = (tr("пользователь не выделил область") if action == "region" else
                   tr("запись не шла") if action == "record_stop" else tr("ShareX не сохранил файл"))
            return ToolResult.failure(tr("Нового файла нет: {0}", why), tool_name=self.name)
        note = {} if action == "record_stop" else {"note": tr("Снимок и в буфере обмена.")}
        return ToolResult.success({"file": str(path), **note}, tool_name=self.name)

    def _wait(self, since: float, seconds: float) -> Path | None:
        cancel = running_cancel_event()
        deadline = time.monotonic() + seconds
        size = -1
        while time.monotonic() < deadline and not (cancel is not None and cancel.is_set()):
            path = newest(self.folder, since)
            if path is not None:
                now = path.stat().st_size
                if now == size:  # stopped growing
                    return path
                size = now
            time.sleep(0.25)
        return None


def register_sharex_tools(registry: Any, session: Any = None) -> None:
    registry.register(ShareXTool())
