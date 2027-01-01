"""The animation on Win+Alt: a small figure over the desktop while Jarvis listens and answers.

Clicks go through it to the program below, except in two places the page
names (``set_spots``): the figure stops Jarvis, the text of the phrase can be
corrected by hand. Only a click on the text takes the focus. Windows has no
"click-through except here", so the window changes its flags when the cursor
comes to one of these places. The page is kept loaded and hidden: it must
appear at the moment of the key press, not a second later.
"""
from __future__ import annotations

import os
import sys
from typing import Any

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QCursor, QGuiApplication

from assistant.ui_web.host import WebView

#: Room for the largest figure. Always the same: a window that changes its size goes blank for a frame.
SIZE = (460, 500)
#: Size of the figure chosen in the settings, 1 = as designed.
SCALE = (0.5, 2.0)
PREVIEW_MS = 1600
#: How often the cursor is compared with the places that can be clicked.
HOVER_MS = 30
#: Loading the voice models on the first press may take a while.
START_TIMEOUT_MS = 25_000
LEAVE_MS = 900


class ListenOverlay(WebView):
    def __init__(self, api: Any, profile: Any = None) -> None:
        super().__init__(api, None, "overlay.html", profile, clear=True)
        flag = Qt.WindowType
        self.setWindowFlags(flag.Tool | flag.FramelessWindowHint | flag.WindowStaysOnTopHint
                            | flag.WindowTransparentForInput | flag.WindowDoesNotAcceptFocus
                            | flag.NoDropShadowWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_QuitOnClose, False)
        self.scale = clean_scale(api.app.config.raw.get("ui", {}).get("overlay_scale", 1))
        self.resize(*SIZE)
        self._spoke = False  # something happened since the key press
        self._leave = QTimer(self, singleShot=True)
        self._leave.timeout.connect(self.leave)
        self._gone = QTimer(self, singleShot=True, interval=LEAVE_MS)
        self._gone.timeout.connect(self.hide)
        self._text_spot: list[float] | None = None
        self._ball_spot: list[float] | None = None
        self._over = ""
        self._previewing = False
        self._before = 0  # the window to give the focus back to
        self._hover = QTimer(self, interval=HOVER_MS)
        self._hover.timeout.connect(self._look_under_cursor)

    # --- size ------------------------------------------------------------------------

    def _fit(self) -> None:
        """At the bottom of the screen where the cursor is."""
        screen = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
        if screen is not None:
            area = screen.availableGeometry()
            self.move(area.center().x() - self.width() // 2, area.bottom() - self.height() - 8)

    def preview(self, scale: float) -> None:
        """The slider is being moved: the figure shows itself in the new size."""
        self.scale = clean_scale(scale)
        busy = self.isVisible() and not self._previewing
        if not busy:
            self._gone.stop()
            self._leave.start(PREVIEW_MS)
            if not self._previewing:
                self._previewing = True
                self._fit()
                self.show()
                self.bridge.push("appear", {**self.api.state(), "scene": "wait", "quick": True})
        self.bridge.push("size", {"scale": self.scale, "say": not busy})

    # --- the places that can be clicked ------------------------------------------

    @property
    def editing(self) -> bool:
        return bool(getattr(self.api.w.voice.hf, "editing", False))

    def set_spots(self, text: list[float] | None, ball: list[float] | None) -> None:
        """Page pixels: the text [x, y, width, height] and the figure [x, y, radius]."""
        self._text_spot, self._ball_spot = text, ball

    def spot_at(self, x: float, y: float) -> str:
        if self._text_spot:
            left, top, width, height = self._text_spot
            if left <= x <= left + width and top <= y <= top + height:
                return "text"
        if self._ball_spot:
            cx, cy, r = self._ball_spot
            if (x - cx) ** 2 + (y - cy) ** 2 <= r * r:
                return "ball"
        return ""

    def _look_under_cursor(self) -> None:
        at = self.mapFromGlobal(QCursor.pos())
        over = self.spot_at(at.x(), at.y()) if self.rect().contains(at) else ""
        if over != self._over:
            self._over = over
            if over == "text" and not self.editing:
                self._before = _foreground()  # a click is about to take the focus from it
            self._let_through(over)

    def _let_through(self, over: str) -> None:
        window = self.windowHandle()
        if window is None:
            return
        window.setFlag(Qt.WindowType.WindowTransparentForInput, not over)
        # A click on the figure must not take the focus away from the user's program.
        window.setFlag(Qt.WindowType.WindowDoesNotAcceptFocus, over != "text" and not self.editing)

    def take_focus(self) -> None:
        """The text is being corrected: the keys belong to it."""
        self._let_through(self._over or "text")
        self.activateWindow()
        self.setFocus()

    def give_focus_back(self) -> None:
        before, self._before = self._before, 0
        if before and self.isActiveWindow():
            _to_foreground(before)
        self._let_through(self._over)

    def hideEvent(self, event: Any) -> None:  # noqa: N802
        self._hover.stop()
        self._previewing = False
        self._over = ""
        self._let_through("")
        super().hideEvent(event)

    def wants(self, kind: str) -> bool:
        return self.isVisible() or kind in ("look", "lang")

    def _push(self, kind: str, data: Any) -> None:
        if kind == "state":
            self.follow(str(data.get("scene")))
        super()._push(kind, data)

    def appear(self) -> None:
        """The hotkey was pressed."""
        if self.isVisible() and self.editing:
            return  # the user is correcting the text: he only wants to say more
        self._gone.stop()
        self._spoke = self._previewing = False
        self._leave.start(START_TIMEOUT_MS)
        self._fit()
        self.show()
        self._hover.start()
        self.bridge.push("appear", self.api.state())

    def follow(self, scene: str) -> None:
        """Stay while Jarvis is busy, go away soon after he is done."""
        if not self.isVisible():
            return
        if self.editing:
            self._leave.stop()
            return
        if scene in ("wait", "error"):
            if self._spoke or scene == "error":
                self._leave.start(3200 if scene == "error" else 700)
            return
        self._spoke = True
        self._leave.stop()
        if self._gone.isActive():  # he is needed again while leaving
            self._gone.stop()
            self.bridge.push("appear", self.api.state())

    def leave(self) -> None:
        self._previewing = False
        if self.isVisible() and not self.editing:
            self.bridge.push("leave", {})
            self._gone.start()


def clean_scale(value: Any) -> float:
    try:
        return round(min(SCALE[1], max(SCALE[0], float(value))), 2)
    except (TypeError, ValueError):
        return 1.0


def _foreground() -> int:
    """The window of the other program that has the focus now (0 if it is ours)."""
    if sys.platform != "win32":
        return 0
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    user32.GetForegroundWindow.restype = wintypes.HWND
    hwnd, pid = user32.GetForegroundWindow(), wintypes.DWORD()
    if hwnd:
        user32.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(pid))
    return int(hwnd) if hwnd and pid.value != os.getpid() else 0


def _to_foreground(hwnd: int) -> None:
    import ctypes
    from ctypes import wintypes

    ctypes.windll.user32.SetForegroundWindow(wintypes.HWND(hwnd))


__all__ = ["ListenOverlay"]
