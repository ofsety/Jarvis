"""The animation on Win+Alt: a small figure over the desktop while Jarvis listens and answers.

It never takes the focus and lets every click through, so the program under
it keeps working. The page is kept loaded and hidden: it must appear at the
moment of the key press, not a second later.
"""
from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QCursor, QGuiApplication

from assistant.ui_web.host import WebView

SIZE = (340, 232)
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
        self.resize(*SIZE)
        self._spoke = False  # something happened since the key press
        self._leave = QTimer(self, singleShot=True)
        self._leave.timeout.connect(self.leave)
        self._gone = QTimer(self, singleShot=True, interval=LEAVE_MS)
        self._gone.timeout.connect(self.hide)

    def wants(self, kind: str) -> bool:
        return self.isVisible() or kind in ("look", "lang")

    def _push(self, kind: str, data: Any) -> None:
        if kind == "state":
            self.follow(str(data.get("scene")))
        super()._push(kind, data)

    def appear(self) -> None:
        """At the bottom of the screen where the cursor is."""
        self._gone.stop()
        self._spoke = False
        self._leave.start(START_TIMEOUT_MS)
        screen = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
        if screen is not None:
            area = screen.availableGeometry()
            self.move(area.center().x() - self.width() // 2, area.bottom() - self.height() - 8)
        self.show()
        self.bridge.push("appear", self.api.state())

    def follow(self, scene: str) -> None:
        """Stay while Jarvis is busy, go away soon after he is done."""
        if not self.isVisible():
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
        if self.isVisible():
            self.bridge.push("leave", {})
            self._gone.start()


__all__ = ["ListenOverlay"]
