"""Mouse and keyboard for ``screen_do``: real clicks, seen by the user.

Every action names the window it is meant for. Before a click the place is
checked again: if another program is there by now, nothing is pressed. Jarvis
never presses its own windows, so it cannot approve its own questions.
"""
from __future__ import annotations

import ctypes
import os
import time
from ctypes import wintypes

from assistant.tools.desktop_view import _user32, _virtual_screen, pid_of

KEYS = {"enter": 0x0D, "tab": 0x09, "esc": 0x1B, "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
        "pageup": 0x21, "pagedown": 0x22, "home": 0x24, "end": 0x23}
_EXTENDED = {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28}


class WrongWindow(RuntimeError):
    """Something else is at that place now."""


class _Mouse(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("data", wintypes.DWORD), ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("extra", ctypes.c_size_t)]


class _Key(ctypes.Structure):
    _fields_ = [("vk", wintypes.WORD), ("scan", wintypes.WORD), ("flags", wintypes.DWORD), ("time", wintypes.DWORD),
                ("extra", ctypes.c_size_t)]


class _Union(ctypes.Union):
    _fields_ = [("mouse", _Mouse), ("key", _Key)]


class _Input(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _Union)]


def _send(events: list[_Input]) -> None:
    array = (_Input * len(events))(*events)
    if _user32().SendInput(len(events), array, ctypes.sizeof(_Input)) != len(events):
        raise OSError("Windows did not accept the input")


def _mouse(flags: int, x: int = 0, y: int = 0, data: int = 0) -> _Input:
    left, top, right, bottom = _virtual_screen()
    dx = round((x - left) * 65535 / max(1, right - left - 1))
    dy = round((y - top) * 65535 / max(1, bottom - top - 1))
    return _Input(0, _Union(mouse=_Mouse(dx, dy, data & 0xFFFFFFFF, flags, 0, 0)))


def _key(vk: int, up: bool = False, scan: int = 0) -> _Input:
    flags = (2 if up else 0) | (4 if scan else 0) | (1 if vk in _EXTENDED else 0)
    return _Input(1, _Union(key=_Key(vk, scan, flags, 0, 0)))


def cursor() -> tuple[int, int]:
    point = wintypes.POINT()
    _user32().GetCursorPos(ctypes.byref(point))
    return point.x, point.y


def to_front(hwnd: int) -> bool:
    """Make the window active (Windows lets only the active program do that directly)."""
    u = _user32()
    front = u.GetForegroundWindow()
    if front and (front == hwnd or pid_of(front) == pid_of(hwnd)):
        return True
    mine = ctypes.WinDLL("kernel32").GetCurrentThreadId()
    theirs = u.GetWindowThreadProcessId(wintypes.HWND(front or 0), None)
    u.AttachThreadInput(mine, theirs, True)
    try:
        u.SetForegroundWindow(wintypes.HWND(hwnd))
    finally:
        u.AttachThreadInput(mine, theirs, False)
    time.sleep(0.12)
    front = u.GetForegroundWindow()
    return bool(front) and pid_of(front) == pid_of(hwnd)


def _check(x: int, y: int, pid: int) -> None:
    under = pid_of(_user32().WindowFromPoint(wintypes.POINT(x, y)) or 0)
    if under == os.getpid() or under != pid:
        raise WrongWindow


def click(x: int, y: int, pid: int, kind: str = "click") -> None:
    _check(x, y, pid)
    _send([_mouse(0x0001 | 0x8000 | 0x4000, x, y)])  # move, absolute, whole desktop
    time.sleep(0.05)  # programs highlight the button first
    _check(x, y, pid)
    down, up = (0x0008, 0x0010) if kind == "right" else (0x0002, 0x0004)
    for _ in range(2 if kind == "double" else 1):
        _send([_mouse(down), _mouse(up)])
        time.sleep(0.04)


def scroll(x: int, y: int, pid: int, down: bool = True) -> None:
    _check(x, y, pid)
    _send([_mouse(0x0001 | 0x8000 | 0x4000, x, y)])
    _send([_mouse(0x0800, data=-600 if down else 600)])


def press(key: str, pid: int) -> None:
    _active(pid)
    vk = KEYS[key]
    _send([_key(vk), _key(vk, up=True)])


def type_text(text: str, pid: int, replace: bool = True) -> None:
    """Into the field that has the focus. A line break would press Enter: it becomes a space."""
    _active(pid)
    if replace:
        _send([_key(0x11), _key(0x41), _key(0x41, up=True), _key(0x11, up=True)])  # Ctrl+A
    raw = " ".join(text.split()).encode("utf-16-le")
    for i in range(0, len(raw), 2):
        unit = int.from_bytes(raw[i:i + 2], "little")
        _send([_key(0, scan=unit), _key(0, up=True, scan=unit)])


def _active(pid: int) -> None:
    front = _user32().GetForegroundWindow()
    if not front or pid_of(front) != pid or pid == os.getpid():
        raise WrongWindow


__all__ = ["KEYS", "WrongWindow", "click", "cursor", "press", "scroll", "to_front", "type_text"]
