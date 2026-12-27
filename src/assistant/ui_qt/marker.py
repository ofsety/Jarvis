"""The frame around the button Jarvis talks about.

A click-through window above everything: it never takes the focus and does
not appear in screenshots. It goes away when the mouse reaches the button.
Coordinates are physical pixels, so it is placed with SetWindowPos.
"""
from __future__ import annotations

import math
import sys
import time
from typing import Any, Sequence

from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QWidget

SHOW_S = 7.0
FADE_S = 0.25
MARGIN = 14  # physical pixels around the button


class Marker(QWidget):
    def __init__(self) -> None:
        super().__init__(None)
        flag = Qt.WindowType
        self.setWindowFlags(flag.Tool | flag.FramelessWindowHint | flag.WindowStaysOnTopHint
                            | flag.WindowTransparentForInput | flag.WindowDoesNotAcceptFocus
                            | flag.NoDropShadowWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_QuitOnClose, False)
        self.color = QColor("#ff3d8b")
        self._rect: tuple[int, int, int, int] = (0, 0, 0, 0)
        self._shown_at = 0.0
        self._leaving_at = 0.0
        self._timer = QTimer(self, interval=33)
        self._timer.timeout.connect(self._tick)

    def point(self, rect: Sequence[int], color: str = "") -> None:
        """Frame ``rect`` (left, top, right, bottom on the screen)."""
        if len(rect) != 4:
            return
        self._rect = (int(rect[0]), int(rect[1]), int(rect[2]), int(rect[3]))
        if color:
            self.color = QColor(color)
        self._shown_at, self._leaving_at = time.monotonic(), 0.0
        left, top, right, bottom = self._rect
        x, y, w, h = left - MARGIN, top - MARGIN, right - left + 2 * MARGIN, bottom - top + 2 * MARGIN
        if sys.platform == "win32":
            import ctypes

            user32 = ctypes.windll.user32
            hwnd = ctypes.c_void_p(int(self.winId()))
            user32.SetWindowDisplayAffinity(hwnd, 0x11)  # not in screenshots
            self.show()
            user32.SetWindowPos(hwnd, ctypes.c_void_p(-1), x, y, w, h, 0x0010)  # topmost, not activated
        else:
            self.setGeometry(x, y, w, h)
            self.show()
        self._timer.start()
        self.update()

    def _tick(self) -> None:
        now = time.monotonic()
        if self._leaving_at:
            if now - self._leaving_at > FADE_S:
                self._timer.stop()
                self.hide()
                return
        elif now - self._shown_at > SHOW_S or (now - self._shown_at > 0.6 and self._reached()):
            self._leaving_at = now
        self.update()

    def _reached(self) -> bool:
        if sys.platform != "win32":
            return False
        from assistant.tools.desktop_input import cursor

        x, y = cursor()
        return self._rect[0] <= x <= self._rect[2] and self._rect[1] <= y <= self._rect[3]

    def paintEvent(self, _event: Any) -> None:  # noqa: N802
        now = time.monotonic()
        age = now - self._shown_at
        alpha = min(1.0, age / 0.15) if not self._leaving_at else max(0.0, 1 - (now - self._leaving_at) / FADE_S)
        pulse = 0.5 + 0.5 * math.cos(age * 4.2)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        # White under the color: visible on any background.
        for color, width, strength in ((QColor("#ffffff"), 6.0, 0.9), (QColor(self.color), 3.0, 1.0)):
            color.setAlphaF(alpha * strength)
            painter.setPen(QPen(color, width))
            gap = 3.5 + 2.5 * pulse
            painter.drawRoundedRect(QRectF(self.rect()).adjusted(gap, gap, -gap, -gap), 8, 8)


__all__ = ["Marker"]
