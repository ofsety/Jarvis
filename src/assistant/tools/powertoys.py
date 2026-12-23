"""PowerToys: colour picker, text from the screen, ruler, window zones, no-sleep, pictures.

Three official ways, none of which presses keys:

* named events - PowerToys waits on them to open its own tools (names from
  ``src/common/interop/shared_constants.h`` in microsoft/PowerToys);
* its command-line programs in ``PowerToys\\bin`` (zones, OCR of a file,
  conversion, picture size);
* Awake's settings file, which it watches for changes.
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Callable

from assistant.i18n import tr
from assistant.tools import _proc, lan
from assistant.tools.base import Tool, ToolPermission, ToolResult

ROOTS = (r"%LOCALAPPDATA%\PowerToys", r"%ProgramFiles%\PowerToys")
#: action -> (event, PowerToys module, what the user does next)
EVENTS: dict[str, tuple[str, str, str]] = {
    "color_picker": (r"Local\ShowColorPickerEvent-8c46be2a-3e05-4186-b56b-4ae986ef2525", "ColorPicker",
                     "Клик по нужной точке скопирует цвет."),
    "text_from_screen": (r"Local\PowerOCREvent-dc864e06-e1af-4ecc-9078-f98bee745e3a", "TextExtractor",
                         "Пользователь выделяет область, распознанный текст попадает в буфер обмена."),
    "ruler": (r"Local\MeasureToolEvent-3d46745f-09b3-4671-a577-236be7abd199", "Measure Tool",
              "Сверху появится панель линейки; Esc — закрыть."),
    "pin_window": (r"Local\AlwaysOnTopPinEvent-892e0aa2-cfa8-4cc4-b196-ddeb32314ce8", "AlwaysOnTop",
                   "Активное окно закреплено поверх остальных (повторный вызов открепляет)."),
    "zones_editor": (r"Local\FancyZones-ToggleEditorEvent-1e174338-06a3-472b-874d-073b21c62f14", "FancyZones",
                     "Открыт редактор зон."),
    "shortcuts": (r"Local\ShortcutGuide-TriggerEvent-d4275ad3-2531-4d19-9252-c0becbd9b496", "Shortcut Guide",
                  "Показаны сочетания клавиш."),
    "find_mouse": (r"Local\FindMyMouseTriggerEvent-5a9dc5f4-1c74-4f2f-a66f-1b9b6a2f9b23", "FindMyMouse",
                   "Курсор подсвечен."),
}
LAYOUTS = ("focus", "columns", "rows", "grid", "priority-grid", "blank")
CONVERT = {"mp3": "transcode-to-mp3", "mp4": "transcode-to-mp4"}


def root() -> Path | None:
    for raw in ROOTS:
        path = Path(os.path.expandvars(raw))
        if (path / "PowerToys.exe").is_file():
            return path
    return None


def signal(event: str) -> bool:
    """Set a named event that PowerToys listens to. False = nobody listens."""
    if sys.platform != "win32":
        return False
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenEventW.restype = wintypes.HANDLE
    kernel.OpenEventW.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR)
    kernel.SetEvent.argtypes = kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    handle = kernel.OpenEventW(0x0002, False, event)  # EVENT_MODIFY_STATE
    if not handle:
        return False
    try:
        return bool(kernel.SetEvent(handle))
    finally:
        kernel.CloseHandle(handle)


def is_running() -> bool:
    import psutil

    return any((p.info["name"] or "").lower() == "powertoys.exe" for p in psutil.process_iter(["name"]))


def awake_settings_path() -> Path:
    return Path(os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\PowerToys\Awake\settings.json"))


class PowerToysTool(Tool):
    name = "powertoys"
    group = "powertoys"
    description = (
        "Утилиты Windows (PowerToys): color_picker — пипетка; text_from_screen — выделить и скопировать текст с "
        "экрана; text_from_image — текст из картинки (file), на этом компьютере; ruler — линейка; pin_window — "
        "активное окно поверх остальных; layout — раскладка зон окон (layout); zones_editor; keep_awake — не давать "
        "компьютеру спать (minutes; 0 — без срока; экран тоже не гаснет), awake_off — снова обычный сон; "
        "resize_images — уменьшить картинки (files, max_side в пикселях), рядом появятся копии; convert — аудио или "
        "видео (file) в mp3/mp4 (to); shortcuts — подсказка клавиш; find_mouse — где курсор.")
    permission = ToolPermission.LOW
    timeout = 600.0
    parameters = {"type": "object", "properties": {
        "action": {"type": "string", "enum": [*EVENTS, "layout", "keep_awake", "awake_off", "text_from_image",
                                              "resize_images", "convert"]},
        "layout": {"type": "string", "enum": list(LAYOUTS)}, "minutes": {"type": "integer"},
        "file": {"type": "string"}, "files": {"type": "array", "items": {"type": "string"}},
        "max_side": {"type": "integer"}, "to": {"type": "string", "enum": list(CONVERT)}},
        "required": ["action"]}

    def __init__(self, *, folder: Path | None = None, runner: Callable[..., _proc.ProcResult] | None = None,
                 spawner: Callable[..., int] | None = None, signaller: Callable[[str], bool] = signal,
                 running: Callable[[], bool] = is_running, awake: Path | None = None) -> None:
        self._folder = folder
        self._run = runner or _proc.run
        self._spawn = spawner or _proc.spawn
        self._signal = signaller
        self._running = running
        self._awake = awake

    def execute(self, **kwargs: Any) -> ToolResult:
        folder = self._folder or root()
        if folder is None:
            return ToolResult.failure(tr("PowerToys не установлены (winget install Microsoft.PowerToys)"),
                                      tool_name=self.name)
        action = str(kwargs.get("action") or "")
        try:
            if action in EVENTS:
                data = self._event(folder, action)
            elif action in ("keep_awake", "awake_off"):
                data = self._keep_awake(folder, action == "keep_awake", int(kwargs.get("minutes") or 0))
            elif action == "layout":
                data = self._layout(folder, str(kwargs.get("layout") or ""))
            elif action == "text_from_image":
                out = self._cli(folder, "AdvancedPaste", ["transform", "--action", "image-to-text", "--input",
                                                          str(self._one(kwargs)), "--stdout", "--json"])
                data = {"text": str(json.loads(out).get("output") or "")[:8000]}
            elif action == "resize_images":
                data = self._resize(folder, kwargs)
            elif action == "convert":
                data = self._convert(folder, kwargs)
            else:
                raise ValueError(tr("Неизвестное действие {0}", action))
        except (ValueError, OSError) as exc:
            return ToolResult.failure(str(exc), tool_name=self.name)
        return ToolResult.success(data, tool_name=self.name)

    # --- pieces ------------------------------------------------------------

    def _ensure_running(self, folder: Path) -> bool:
        """True if PowerToys had to be started just now."""
        if self._running():
            return False
        self._spawn([str(folder / "PowerToys.exe")], cwd=str(folder))
        return True

    def _event(self, folder: Path, action: str) -> dict[str, Any]:
        event, module, note = EVENTS[action]
        note = tr(note)
        deadline = time.monotonic() + (15 if self._ensure_running(folder) else 0)
        while not self._signal(event):
            if time.monotonic() >= deadline:
                raise ValueError(tr("PowerToys не откликаются: модуль «{0}» выключен. Включить его "
                                    "можно в настройках PowerToys.",
                                    module))
            time.sleep(0.3)
        return {"started": action, "note": note}

    def _keep_awake(self, folder: Path, on: bool, minutes: int) -> dict[str, Any]:
        self._ensure_running(folder)
        path = self._awake or awake_settings_path()
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
            props = data["properties"]
        except (OSError, ValueError, KeyError) as exc:
            raise ValueError(tr("Модуль Awake в PowerToys ещё не настроен: открой настройки PowerToys → Awake")) from exc
        minutes = max(0, min(minutes, 7 * 24 * 60))
        if not on:
            props.update(mode=0, keepDisplayOn=False)
        elif minutes:
            props.update(mode=2, intervalHours=minutes // 60, intervalMinutes=minutes % 60, keepDisplayOn=True)
        else:
            props.update(mode=1, keepDisplayOn=True)
        tmp = path.with_name(path.name + ".jarvis")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        tmp.replace(path)
        if not on:
            return {"awake": False}
        return {"awake": True, "for_minutes": minutes or tr("пока не отменят"),
                "note": tr("На экране блокировки не действует.")}

    def _layout(self, folder: Path, layout: str) -> dict[str, Any]:
        if layout not in LAYOUTS:
            raise ValueError(tr("Раскладки: {0}", ', '.join(LAYOUTS)))
        self._ensure_running(folder)
        self._cli(folder, "FancyZones", ["set-layout", layout])
        return {"layout": layout, "note": tr("Окно встаёт в зону, если тащить его с зажатым Shift.")}

    @staticmethod
    def _one(args: dict[str, Any]) -> Path:
        files, problem = lan.local_files(args.get("file") or args.get("files") or None)
        if problem or not files:
            raise ValueError(problem or tr("Нужен file — полный путь к файлу"))
        return files[0]

    def _resize(self, folder: Path, args: dict[str, Any]) -> dict[str, Any]:
        files, problem = lan.local_files(args.get("files") or args.get("file") or None)
        if problem or not files:
            raise ValueError(problem or tr("Нужен files — пути к картинкам"))
        side = max(16, min(int(args.get("max_side") or 1600), 20000))
        made = []
        for path in files[:50]:
            target = _free(path.with_name(f"{path.stem}_{side}{path.suffix}"))
            self._cli(folder, "ImageResizer", ["-w", str(side), "-h", str(side), "-u", "Pixel", "-f", "Fit",
                                               "--shrink-only", "-n", target.stem, "-d", str(path.parent), str(path)])
            made += [str(target)] if target.is_file() else []
        if not made:
            raise ValueError(tr("PowerToys не создали ни одной картинки: формат не поддерживается?"))
        return {"files": made}

    def _convert(self, folder: Path, args: dict[str, Any]) -> dict[str, Any]:
        source, to = self._one(args), str(args.get("to") or "mp3")
        if to not in CONVERT:
            raise ValueError(tr("Можно в mp3 или mp4"))
        target = _free(source.with_suffix(f".{to}"))
        self._cli(folder, "AdvancedPaste", ["transform", "--action", CONVERT[to], "--input", str(source),
                                            "--output", str(target), "--json"], timeout=590)
        return {"file": str(target)}

    def _cli(self, folder: Path, program: str, args: list[str], timeout: float = 60) -> str:
        exe = folder / "bin" / f"PowerToys.{program}.CLI.exe"
        if not exe.is_file():
            raise ValueError(tr("В этой версии PowerToys нет {0}: обнови PowerToys", exe.name))
        # stdin is closed on purpose: some of these programs wait for piped input.
        res = self._run([str(exe), *args], timeout=timeout, stdin="")
        if not res.ok:
            raise ValueError(f"PowerToys: {_reason(res)}")
        return res.stdout


def _reason(res: _proc.ProcResult) -> str:
    try:
        error = json.loads(res.stdout).get("error")
        return str(error.get("message") if isinstance(error, dict) else error)[:300]
    except (ValueError, AttributeError):
        return ((res.stderr or res.stdout).strip() or f"код {res.code}")[:300]


def _free(path: Path) -> Path:
    n, candidate = 1, path
    while candidate.exists():
        candidate = path.with_name(f"{path.stem} ({n}){path.suffix}")
        n += 1
    return candidate


def register_powertoys_tools(registry: Any, session: Any = None) -> None:
    registry.register(PowerToysTool())

