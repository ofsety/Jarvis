"""«Сфера»: the Home page scene, an animated orb that follows Jarvis' state.

Drawn with QPainter (no assets). It breathes slowly while Jarvis waits,
pulses while it listens, swirls while it thinks and ripples while it speaks.
The timer runs only while the widget is visible, so a hidden Home page
costs nothing.
"""
from __future__ import annotations

import math
import time
from typing import Any

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QPen, QRadialGradient
from PySide6.QtWidgets import QSizePolicy, QWidget

#: state -> (color or "" for the accent, speed, amplitude)
MOTION = {
    "idle": ("", 0.6, 0.03), "off": ("", 0.4, 0.02), "hotkey_only": ("", 0.5, 0.025),
    "armed": ("", 0.8, 0.04), "recording": ("#ff6b6b", 2.6, 0.09), "continuation": ("#ff6b6b", 2.0, 0.07),
    "confirming": ("#e3a530", 1.8, 0.06), "transcribing": ("#a371f7", 2.2, 0.05),
    "thinking": ("#a371f7", 2.8, 0.05), "speaking": ("#3fb950", 3.4, 0.08), "error": ("#8b949e", 0.3, 0.01),
}


class SphereScene(QWidget):
    def __init__(self, accent: str = "#ff3d8b", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.accent = accent
        self.state = "idle"
        self._t0 = time.monotonic()
        self.setMinimumSize(160, 160)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.timer = QTimer(self)
        self.timer.setInterval(33)
        self.timer.timeout.connect(self.update)

    def set_accent(self, color: str) -> None:
        self.accent = color
        self.update()

    def set_state(self, state: str) -> None:
        self.state = state if state in MOTION else "idle"
        self.update()

    def showEvent(self, event: Any) -> None:  # noqa: N802
        self.timer.start()
        super().showEvent(event)

    def hideEvent(self, event: Any) -> None:  # noqa: N802
        self.timer.stop()
        super().hideEvent(event)

    def color(self) -> QColor:
        name, _speed, _amp = MOTION.get(self.state, MOTION["idle"])
        return QColor(name or self.accent)

    def paintEvent(self, event: Any) -> None:  # noqa: N802
        _name, speed, amp = MOTION.get(self.state, MOTION["idle"])
        t = time.monotonic() - self._t0
        base = self.color()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        c = QPointF(w / 2, h / 2)
        r = min(w, h) * 0.30 * (1 + amp * math.sin(t * speed * 2))

        # halo
        halo = QRadialGradient(c, r * 1.9)
        glow = QColor(base)
        glow.setAlpha(90)
        halo.setColorAt(0.0, glow)
        glow.setAlpha(0)
        halo.setColorAt(1.0, glow)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(halo)
        p.drawEllipse(c, r * 1.9, r * 1.9)

        # orb: bright core to deep edge, light from the upper left
        orb = QRadialGradient(QPointF(c.x() - r * 0.35, c.y() - r * 0.4), r * 1.35)
        orb.setColorAt(0.0, QColor(base).lighter(190))
        orb.setColorAt(0.35, base)
        orb.setColorAt(1.0, QColor(base).darker(380))
        p.setBrush(orb)
        p.drawEllipse(c, r, r)

        # orbit rings
        for i in range(3):
            ring = QColor(base).lighter(140)
            ring.setAlpha(150 - i * 40)
            pen = QPen(ring)
            pen.setWidthF(max(1.0, r * 0.025))
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.save()
            p.translate(c)
            p.rotate((t * speed * (18 + i * 9) + i * 60) % 360)
            rr = r * (1.25 + i * 0.16)
            p.drawEllipse(QRectF(-rr, -rr * 0.36, rr * 2, rr * 0.72))
            p.restore()

        # speaking/listening ripples
        if self.state in ("speaking", "recording", "continuation"):
            for i in range(3):
                phase = (t * speed * 0.35 + i / 3) % 1.0
                ripple = QColor(base)
                ripple.setAlpha(int(120 * (1 - phase)))
                pen = QPen(ripple)
                pen.setWidthF(2.0)
                p.setPen(pen)
                rr = r * (1.05 + phase * 0.9)
                p.drawEllipse(c, rr, rr)
        p.end()
