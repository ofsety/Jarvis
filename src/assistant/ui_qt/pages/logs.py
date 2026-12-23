"""Logs page: tail of the application log (already redacted, redacted again)."""
from __future__ import annotations

from collections import deque
from pathlib import Path
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QTimer
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QHBoxLayout, QPlainTextEdit, QPushButton, QVBoxLayout, QWidget

from assistant.config.logging import redact
from assistant.config.settings import load_settings
from assistant.i18n import tr
from assistant.ui_qt.widgets import muted, title

if TYPE_CHECKING:  # pragma: no cover
    from assistant.app import App

TAIL_LINES = 400


def tail(path: Path, lines: int = TAIL_LINES) -> str:
    if not path.is_file():
        return tr("Лог-файл ещё не создан: {0}", path)
    with path.open("r", encoding="utf-8", errors="replace") as fh:
        return "".join(deque(fh, maxlen=lines))


class LogsPage(QWidget):
    def __init__(self, app: App) -> None:
        super().__init__()
        self.app = app
        self.path = load_settings().logs_dir / "assistant.log"
        self.view = QPlainTextEdit()
        self.view.setReadOnly(True)
        self.view.setFont(QFont("Consolas", 9))
        refresh = QPushButton(tr("Обновить"))
        refresh.clicked.connect(self.refresh)
        head = QHBoxLayout()
        head.addWidget(title(tr("Логи")))
        head.addStretch(1)
        head.addWidget(refresh)
        layout = QVBoxLayout(self)
        layout.addLayout(head)
        layout.addWidget(muted(tr("{0} — последние {1} строк. Ключи и токены в логах маскируются.",
                                  self.path, TAIL_LINES)))
        layout.addWidget(self.view, 1)
        self.timer = QTimer(self)
        self.timer.setInterval(2000)
        self.timer.timeout.connect(self.refresh)

    def showEvent(self, event: Any) -> None:  # noqa: N802
        self.refresh()
        self.timer.start()
        super().showEvent(event)

    def hideEvent(self, event: Any) -> None:  # noqa: N802
        self.timer.stop()
        super().hideEvent(event)

    def refresh(self) -> None:
        text = redact(tail(self.path))
        if text != self.view.toPlainText():
            self.view.setPlainText(text)
            bar = self.view.verticalScrollBar()
            bar.setValue(bar.maximum())
