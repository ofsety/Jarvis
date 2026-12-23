"""Power and quiet: lock, screen off, sleep, shutdown/restart, «не беспокоить».

Lock and screen off are harmless (LOW). Sleep is MEDIUM. Shutdown and
restart are HIGH: unsaved work in other programs may be lost, so they are
always confirmed, and they start with a delay that ``cancel`` undoes.

«Не беспокоить» is Jarvis's own quiet mode: reminders and notifications
are shown in the tray instead of being spoken. Windows 10 has no public API
for its Focus Assist, so that switch stays with the user.
"""
from __future__ import annotations

import subprocess
import threading
from typing import Any, Callable

from assistant.i18n import tr
from assistant.tools.base import Tool, ToolPermission, ToolResult


class Quiet:
    """Process-wide «не беспокоить» flag (read by reminders and the voice notices)."""

    def __init__(self) -> None:
        self._on = threading.Event()

    @property
    def on(self) -> bool:
        return self._on.is_set()

    def set(self, on: bool) -> None:
        if on:
            self._on.set()
        else:
            self._on.clear()


QUIET = Quiet()

RISK = {"lock": ToolPermission.LOW, "screen_off": ToolPermission.LOW, "sleep": ToolPermission.MEDIUM,
        "hibernate": ToolPermission.MEDIUM, "shutdown": ToolPermission.HIGH, "restart": ToolPermission.HIGH,
        "cancel": ToolPermission.LOW}


def _lock() -> None:
    import ctypes

    ctypes.windll.user32.LockWorkStation()


def _screen_off() -> None:
    import ctypes

    # HWND_BROADCAST, WM_SYSCOMMAND, SC_MONITORPOWER, 2 = off (any input wakes it)
    ctypes.windll.user32.PostMessageW(0xFFFF, 0x0112, 0xF170, 2)


def _suspend(hibernate: bool) -> None:
    import ctypes

    ctypes.windll.powrprof.SetSuspendState(bool(hibernate), False, False)


def _shutdown(args: list[str]) -> None:
    subprocess.run(["shutdown", *args], check=False, capture_output=True,
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


class PowerTool(Tool):
    name = "system_power"
    group = "system"
    description = ("Компьютер: action = lock (заблокировать) | screen_off (выключить экран) | sleep | hibernate | "
                   "shutdown | restart (delay_s — через сколько, по умолчанию 60) | cancel (отменить выключение).")
    parameters = {"type": "object", "properties": {
        "action": {"type": "string", "enum": list(RISK)}, "delay_s": {"type": "integer"}}, "required": ["action"]}
    permission = ToolPermission.HIGH

    def __init__(self, run: dict[str, Callable[..., Any]] | None = None) -> None:
        self._run = run or {"lock": _lock, "screen_off": _screen_off, "suspend": _suspend, "shutdown": _shutdown}

    def permission_for(self, arguments: dict[str, Any]) -> ToolPermission:
        return RISK.get(str(arguments.get("action")), ToolPermission.HIGH)

    def risk_note(self, arguments: dict[str, Any]) -> str:
        if arguments.get("action") in ("shutdown", "restart"):
            return tr("Несохранённые данные в открытых программах могут пропасть.")
        return ""

    def confirm_phrase(self, arguments: dict[str, Any]) -> str:
        delay = int(arguments.get("delay_s") or 60)
        what = {"shutdown": tr("Выключаю компьютер"), "restart": tr("Перезагружаю компьютер"),
                "sleep": tr("Отправляю компьютер в сон"), "hibernate": tr("Отправляю компьютер в гибернацию")}
        phrase = what.get(str(arguments.get("action")), tr("Выполняю"))
        if arguments.get("action") in ("shutdown", "restart"):
            return tr("{0} через {1} сек. Несохранённое может пропасть. Точно?", phrase, delay)
        return tr("{0}. Точно?", phrase)

    def execute(self, **kwargs: Any) -> ToolResult:
        action = str(kwargs.get("action") or "")
        delay = max(0, min(int(kwargs.get("delay_s") or 60), 3600))
        try:
            if action == "lock":
                self._run["lock"]()
            elif action == "screen_off":
                self._run["screen_off"]()
            elif action in ("sleep", "hibernate"):
                # after the answer is spoken, not in the middle of it
                threading.Timer(3.0, self._run["suspend"], args=(action == "hibernate",)).start()
            elif action == "shutdown":
                self._run["shutdown"](["/s", "/t", str(delay)])
            elif action == "restart":
                self._run["shutdown"](["/r", "/t", str(delay)])
            elif action == "cancel":
                self._run["shutdown"](["/a"])
            else:
                return ToolResult.failure(tr("Неизвестное действие {0}", action), tool_name=self.name)
        except Exception as exc:
            return ToolResult.failure(f"{type(exc).__name__}: {exc}", tool_name=self.name)
        data: dict[str, Any] = {"done": action}
        if action in ("shutdown", "restart"):
            data["in_seconds"] = delay
            data["note"] = tr("Отменить: «отмени выключение»")
        return ToolResult.success(data=data, tool_name=self.name)


class QuietTool(Tool):
    name = "do_not_disturb"
    group = "system"
    description = ("Режим «не беспокоить» Jarvis: on=true — напоминания и уведомления не озвучиваются, только "
                   "значок в трее; on=false — снова голосом. (Фокусировку внимания Windows 10 включает сам "
                   "пользователь: у неё нет API.)")
    permission = ToolPermission.SAFE
    has_side_effects = False
    parameters = {"type": "object", "properties": {"on": {"type": "boolean"}}, "required": ["on"]}

    def __init__(self, quiet: Quiet | None = None) -> None:
        self.quiet = quiet or QUIET

    def execute(self, **kwargs: Any) -> ToolResult:
        self.quiet.set(bool(kwargs.get("on")))
        return ToolResult.success(data={"do_not_disturb": self.quiet.on}, tool_name=self.name)


_BRIGHTNESS = ("$ErrorActionPreference='Stop'; $m=Get-CimInstance -Namespace root/wmi WmiMonitorBrightness | "
               "Select-Object -First 1; $v=[int]$m.CurrentBrightness; $w=$v; %s "
               "if ($w -ne $v) { Get-CimInstance -Namespace root/wmi WmiMonitorBrightnessMethods | "
               "Invoke-CimMethod -MethodName WmiSetBrightness -Arguments @{Timeout=[uint32]0;Brightness=[byte]$w} "
               "| Out-Null }; $w")


def _brightness(value: int | None, change: int | None) -> int:
    """Read or set the built-in screen's brightness (WMI, no administrator rights)."""
    from assistant.tools import _proc

    step = f"$w={int(value)};" if value is not None else f"$w=$v+({int(change)});" if change is not None else ""
    script = _BRIGHTNESS % (step + "$w=[Math]::Max(0,[Math]::Min(100,$w));")
    res = _proc.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], timeout=20, stdin="")
    if not res.ok:
        raise OSError(tr("этот экран не даёт менять яркость программно (так бывает с внешними мониторами)"))
    return int(res.stdout.strip().splitlines()[-1])


def _theme(dark: bool) -> None:
    """Windows light/dark mode for apps and the taskbar, applied at once."""
    import ctypes
    import winreg

    key = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, key, 0, winreg.KEY_SET_VALUE) as handle:
        for name in ("AppsUseLightTheme", "SystemUsesLightTheme"):
            winreg.SetValueEx(handle, name, 0, winreg.REG_DWORD, 0 if dark else 1)
    # WM_SETTINGCHANGE to every window, without waiting for hung ones
    ctypes.windll.user32.SendMessageTimeoutW(0xFFFF, 0x001A, 0, "ImmersiveColorSet", 0x0002, 200, None)


class DisplayTool(Tool):
    name = "display_settings"
    group = "system"
    description = ("Экран: brightness — яркость 0..100, change — сделать ярче/темнее на столько процентов (-20), "
                   "theme — dark/light для Windows. Без аргументов — текущая яркость.")
    permission = ToolPermission.LOW
    timeout = 30.0
    parameters = {"type": "object", "properties": {
        "brightness": {"type": "integer"}, "change": {"type": "integer"},
        "theme": {"type": "string", "enum": ["dark", "light"]}}, "required": []}

    def __init__(self, brightness: Callable[[int | None, int | None], int] = _brightness,
                 theme: Callable[[bool], None] = _theme) -> None:
        self._brightness, self._theme = brightness, theme

    def execute(self, **kwargs: Any) -> ToolResult:
        data: dict[str, Any] = {}
        try:
            if kwargs.get("theme") in ("dark", "light"):
                self._theme(kwargs["theme"] == "dark")
                data["theme"] = kwargs["theme"]
            value, change = kwargs.get("brightness"), kwargs.get("change")
            if value is not None or change is not None or not data:
                data["brightness"] = self._brightness(None if value is None else int(value),
                                                      None if change is None else int(change))
        except (OSError, ValueError) as exc:
            return ToolResult.failure(tr("Не получилось: {0}", exc), tool_name=self.name)
        return ToolResult.success(data, tool_name=self.name)


def register_system_tools(registry: Any, session: Any = None) -> None:
    registry.register(DisplayTool())
    registry.register(PowerTool())
    registry.register(QuietTool())
