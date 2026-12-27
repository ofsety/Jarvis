"""What is on the screen, for the model: a picture of one window and its controls.

The controls come from Windows UI Automation (the interface of screen readers):
names and exact places of buttons, fields, links. The model only chooses a
number, so a click lands on the button itself and not near it, and the text of
the window alone (no picture) is enough for a fast model. Programs that draw
everything themselves give no controls; only then a picture is sent.

Everything here is in physical pixels (the process is per-monitor DPI aware).
"""
from __future__ import annotations

import ctypes
import io
import logging
import os
import threading
import time
from ctypes import wintypes
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)

Rect = tuple[int, int, int, int]  # left, top, right, bottom

MAX_SIDE = 1400
#: The window in the prompt: about 1500 tokens (free tiers count them per minute).
LISTING_CHARS = 4800
MAX_CONTROLS = 140
#: A slow program must not hold up the answer: the picture alone is enough then.
CONTROLS_TIMEOUT_S = 1.2

#: UI Automation control types worth naming to the model.
CONTROL_TYPES = {
    50000: "button", 50002: "checkbox", 50003: "combobox", 50004: "field", 50005: "link", 50007: "item",
    50011: "menu item", 50013: "radio", 50015: "slider", 50016: "spinner", 50019: "tab", 50024: "tree item",
    50029: "item", 50031: "split button", 50035: "column", 50020: "text",
}
#: Shell windows that are never "the window the user means".
_SHELL = {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd", "Windows.UI.Core.CoreWindow",
          "NotifyIconOverflowWindow"}


@dataclass(frozen=True)
class Control:
    name: str
    kind: str
    rect: Rect
    enabled: bool = True
    password: bool = False
    #: Contents of a field, "on"/"off" of a checkbox, "selected" for a tab or an item.
    state: str = ""

    @property
    def center(self) -> tuple[int, int]:
        return (self.rect[0] + self.rect[2]) // 2, (self.rect[1] + self.rect[3]) // 2


@dataclass
class View:
    """One look at a window. The picture is taken only when somebody needs it."""

    hwnd: int
    title: str
    rect: Rect
    controls: list[Control] = field(default_factory=list)
    pid: int = 0

    @property
    def telling(self) -> bool:
        """The window says enough about itself to be understood without a picture."""
        inside = [c for c in self.controls if c.kind != "menu item" and c.rect[1] > self.rect[1] + 40]
        # A browser that has not opened its page yet shows only its own buttons, no texts.
        return any(c.kind == "text" for c in inside) and any(c.kind != "text" for c in inside) \
            and sum(len(c.name) for c in inside) >= 40

    def picture(self) -> bytes:
        if _covered_by_me(self.hwnd):
            return to_jpeg(_print_window(self.hwnd)[0])
        from PIL import ImageGrab

        return to_jpeg(ImageGrab.grab(bbox=self.rect, all_screens=True))

    def listing(self, budget: int = LISTING_CHARS) -> str:
        """The window as text; things that can be pressed carry their number.

        In a long window texts are dropped first, buttons last."""
        lines, used = [], 0
        for i, c in enumerate(self.controls, 1):
            if used > budget * (0.6 if c.kind == "text" else 1.0):
                continue
            used += len(c.name) + len(c.state) + 14
            if c.kind == "text":
                lines.append(f"   «{c.name}»")
                continue
            notes = [n for n in (c.state, "" if c.enabled else "disabled", "password" if c.password else "") if n]
            lines.append(f"{i}. {c.kind} «{c.name}»" + (f" [{', '.join(notes)}]" if notes else ""))
        return "\n".join(lines)


# --- windows ------------------------------------------------------------------

def _user32() -> Any:
    u = ctypes.WinDLL("user32", use_last_error=True)
    u.GetForegroundWindow.restype = u.GetWindow.restype = u.GetAncestor.restype = wintypes.HWND
    u.GetTopWindow.restype = u.WindowFromPoint.restype = wintypes.HWND
    u.GetWindow.argtypes = [wintypes.HWND, ctypes.c_uint]
    u.GetAncestor.argtypes = [wintypes.HWND, ctypes.c_uint]
    u.GetTopWindow.argtypes = [wintypes.HWND]
    u.WindowFromPoint.argtypes = [wintypes.POINT]
    u.GetWindowDC.restype = wintypes.HDC
    u.GetWindowDC.argtypes = [wintypes.HWND]
    u.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    u.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, ctypes.c_uint]
    return u


def pid_of(hwnd: int) -> int:
    pid = wintypes.DWORD()
    _user32().GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(pid))
    return int(pid.value)


def _text(hwnd: int, call: str) -> str:
    buf = ctypes.create_unicode_buffer(300)
    getattr(_user32(), call)(wintypes.HWND(hwnd), buf, 300)
    return buf.value


def window_rect(hwnd: int) -> Rect:
    """The visible frame (GetWindowRect includes the invisible resize border)."""
    rect = wintypes.RECT()
    dwm = ctypes.WinDLL("dwmapi")
    if dwm.DwmGetWindowAttribute(wintypes.HWND(hwnd), 9, ctypes.byref(rect), ctypes.sizeof(rect)) != 0:
        _user32().GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(rect))
    return rect.left, rect.top, rect.right, rect.bottom


def _shown(hwnd: int) -> bool:
    u = _user32()
    if not u.IsWindowVisible(wintypes.HWND(hwnd)) or u.IsIconic(wintypes.HWND(hwnd)):
        return False
    cloaked = ctypes.c_int(0)
    ctypes.WinDLL("dwmapi").DwmGetWindowAttribute(wintypes.HWND(hwnd), 14, ctypes.byref(cloaked), 4)
    left, top, right, bottom = window_rect(hwnd)
    return not cloaked.value and right - left > 1 and bottom - top > 1


def _stack() -> list[int]:
    """Visible top-level windows, the uppermost first."""
    u, out = _user32(), []
    hwnd = u.GetTopWindow(None)
    while hwnd and len(out) < 400:
        if _shown(hwnd):
            out.append(int(hwnd))
        hwnd = u.GetWindow(hwnd, 2)
    return out


def user_window() -> int:
    """The window the user means: the active one, or the one behind Jarvis."""
    me = os.getpid()
    front = int(_user32().GetForegroundWindow() or 0)
    if front and pid_of(front) != me and _shown(front) and _text(front, "GetClassNameW") not in _SHELL:
        return front
    for hwnd in _stack():
        left, top, right, bottom = window_rect(hwnd)
        topmost_tool = _user32().GetWindowLongW(wintypes.HWND(hwnd), -20) & 0x080000A0  # tool / click-through / noactivate
        if pid_of(hwnd) != me and not topmost_tool and right - left > 120 and bottom - top > 80 \
                and _text(hwnd, "GetClassNameW") not in _SHELL and _text(hwnd, "GetWindowTextW"):
            return hwnd
    return 0


def _popups(hwnd: int) -> list[int]:
    """Menus, lists and dialogs the same program shows above the window."""
    pid, out = pid_of(hwnd), []
    for other in _stack():
        if other == hwnd:
            break
        if pid_of(other) == pid:
            out.append(other)
    return out[:6]


def _covered_by_me(hwnd: int) -> bool:
    me, (left, top, right, bottom) = os.getpid(), window_rect(hwnd)
    for other in _stack():
        if other == hwnd:
            return False
        if pid_of(other) == me and not _user32().GetWindowLongW(wintypes.HWND(other), -20) & 0x20:
            ol, ot, o_r, ob = window_rect(other)
            if ol < right and o_r > left and ot < bottom and ob > top:
                return True
    return False


# --- picture ------------------------------------------------------------------

def _print_window(hwnd: int) -> tuple[Any, Rect]:
    """The window's own picture, also when something covers it."""
    import win32gui
    import win32ui
    from PIL import Image

    outer = wintypes.RECT()
    _user32().GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(outer))
    w, h = outer.right - outer.left, outer.bottom - outer.top
    dc = win32gui.GetWindowDC(hwnd)
    src = win32ui.CreateDCFromHandle(dc)
    mem = src.CreateCompatibleDC()
    bmp = win32ui.CreateBitmap()
    try:
        bmp.CreateCompatibleBitmap(src, w, h)
        mem.SelectObject(bmp)
        if not _user32().PrintWindow(wintypes.HWND(hwnd), wintypes.HDC(mem.GetSafeHdc()), 2):
            raise OSError("PrintWindow failed")
        image = Image.frombuffer("RGB", (w, h), bmp.GetBitmapBits(True), "raw", "BGRX", 0, 1)
    finally:
        mem.DeleteDC()
        src.DeleteDC()
        win32gui.ReleaseDC(hwnd, dc)
        win32gui.DeleteObject(bmp.GetHandle())
    rect = window_rect(hwnd)
    box = (rect[0] - outer.left, rect[1] - outer.top, rect[2] - outer.left, rect[3] - outer.top)
    return image.crop(box), rect


def _virtual_screen() -> Rect:
    u = _user32()
    left, top = u.GetSystemMetrics(76), u.GetSystemMetrics(77)
    return left, top, left + u.GetSystemMetrics(78), top + u.GetSystemMetrics(79)


def to_jpeg(image: Any, max_side: int = MAX_SIDE) -> bytes:
    image = image.convert("RGB")
    image.thumbnail((max_side, max_side))
    buf = io.BytesIO()
    image.save(buf, "JPEG", quality=78)
    return buf.getvalue()


def grab_screen() -> tuple[bytes, Rect]:
    from PIL import ImageGrab

    image = ImageGrab.grab()
    return to_jpeg(image, 1600), (0, 0, image.width, image.height)


# --- controls (UI Automation) ---------------------------------------------------

_uia_local = threading.local()


def _automation() -> tuple[Any, Any]:
    """(module, IUIAutomation) of this thread."""
    ready = getattr(_uia_local, "ready", None)
    if ready is None:
        import comtypes
        import comtypes.client

        try:
            comtypes.CoInitializeEx(0)  # MTA: no message loop on this thread
        except OSError:
            pass
        comtypes.client.GetModule("UIAutomationCore.dll")
        from comtypes.gen import UIAutomationClient as uia

        auto = comtypes.client.CreateObject(uia.CUIAutomation, interface=uia.IUIAutomation)
        ready = _uia_local.ready = (uia, auto)
    return ready


def read_controls(hwnds: list[int], area: Rect) -> list[Control]:
    uia, auto = _automation()
    cache = auto.CreateCacheRequest()
    # name, type, rectangle, enabled, password, offscreen, value, toggle state, selected
    for prop in (30005, 30003, 30001, 30010, 30019, 30022, 30045, 30086, 30079):
        cache.AddProperty(prop)
    condition = auto.CreateOrConditionFromArray(
        [auto.CreatePropertyCondition(30003, kind) for kind in CONTROL_TYPES])
    condition = auto.CreateAndCondition(condition, auto.CreatePropertyCondition(30022, False))
    out: list[Control] = []
    seen: set[tuple[str, Rect]] = set()
    for hwnd in hwnds:
        found = auto.ElementFromHandle(hwnd).FindAllBuildCache(uia.TreeScope_Descendants, condition, cache)
        for i in range(found.Length):
            el = found.GetElement(i)
            r = el.CachedBoundingRectangle
            rect = (max(r.left, area[0]), max(r.top, area[1]), min(r.right, area[2]), min(r.bottom, area[3]))
            if rect[2] - rect[0] < 4 or rect[3] - rect[1] < 4:
                continue
            name = " ".join((el.CachedName or "").split())[:160 if el.CachedControlType == 50020 else 70]
            kind = CONTROL_TYPES.get(el.CachedControlType, "")
            if (not name and kind != "field") or (name, rect) in seen:
                continue
            seen.add((name, rect))
            password = bool(el.CachedIsPassword)
            out.append(Control(name, kind, rect, bool(el.CachedIsEnabled), password,
                               "" if password else _state(el, kind)))
            if len(out) >= MAX_CONTROLS:
                return out
    return out


def _state(el: Any, kind: str) -> str:
    try:
        if kind in ("field", "combobox"):
            value = el.GetCachedPropertyValueEx(30045, True)
            return "= " + " ".join(value.split())[:80] if isinstance(value, str) and value.strip() else "empty"
        if kind == "checkbox":
            return {0: "off", 1: "on"}.get(el.GetCachedPropertyValueEx(30086, True), "")
        if kind in ("tab", "radio", "item", "tree item"):
            return "selected" if el.GetCachedPropertyValueEx(30079, True) is True else ""
    except Exception:  # an optional detail
        pass
    return ""


def _controls_in_time(hwnds: list[int], area: Rect) -> Any:
    """Start reading; the returned function waits for the result at most until the deadline."""
    box: list[list[Control]] = []

    def work() -> None:
        try:
            box.append(read_controls(hwnds, area))
        except Exception as exc:
            logger.info("window controls unavailable: %s", exc)

    thread = threading.Thread(target=work, daemon=True, name="ui-automation")
    deadline = time.monotonic() + CONTROLS_TIMEOUT_S
    thread.start()

    def result() -> list[Control]:
        thread.join(max(0.0, deadline - time.monotonic()))
        return box[0] if box else []

    return result


def look(hwnd: int = 0) -> View:
    """The window the user means (or ``hwnd``) with its menus and dialogs."""
    hwnd = hwnd or user_window()
    if not hwnd:
        raise OSError("no window")
    screen = _virtual_screen()

    def read() -> View:
        popups = _popups(hwnd)
        rects = [window_rect(h) for h in (*popups, hwnd)]
        area = (max(min(r[0] for r in rects), screen[0]), max(min(r[1] for r in rects), screen[1]),
                min(max(r[2] for r in rects), screen[2]), min(max(r[3] for r in rects), screen[3]))
        if area[2] - area[0] < 2 or area[3] - area[1] < 2:  # minimized or closed meanwhile
            raise OSError("the window is not on the screen")
        return View(hwnd, _text(hwnd, "GetWindowTextW"), area, _controls_in_time([*popups, hwnd], area)(),
                    pid_of(hwnd))

    view = read()
    # Browsers and Electron programs describe the page only after the first question, a moment later.
    for _ in range(3 if _text(hwnd, "GetClassNameW").startswith(("Chrome_WidgetWin", "Mozilla")) else 0):
        if view.telling:
            break
        time.sleep(0.3)
        view = read()
    return view


def warm_up() -> None:
    """The first use loads the UI Automation wrappers (about 0.5 s): do it before it is needed."""
    _controls_in_time([], (0, 0, 0, 0))()


__all__ = ["Control", "Rect", "View", "grab_screen", "look", "pid_of", "read_controls", "user_window", "warm_up",
           "window_rect"]
