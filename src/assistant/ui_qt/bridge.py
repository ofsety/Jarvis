"""Thread plumbing between the assistant core and Qt.

* :func:`run_bg` runs blocking work (LLM calls, audio, probes) in a thread
  pool and delivers the result on the GUI thread.
* :class:`EventBridge` re-emits :class:`EventBus` events as a Qt signal, so
  pages update on the GUI thread whatever thread published.
* :class:`PermissionAsker` lets a worker thread ask the user to confirm a
  risky tool call: the dialog runs on the GUI thread, the worker waits.
"""
from __future__ import annotations

import json
import logging
import threading
from typing import Any, Callable

from PySide6.QtCore import QObject, QRunnable, Qt, QThread, QThreadPool, Signal, Slot
from PySide6.QtWidgets import QApplication, QLabel, QMessageBox, QWidget

from assistant.config.logging import redact
from assistant.i18n import tr

logger = logging.getLogger(__name__)


class _Signals(QObject):
    done = Signal(object)
    failed = Signal(str)


class _Job(QRunnable):
    def __init__(self, fn: Callable[[], Any], signals: _Signals) -> None:
        super().__init__()
        self.fn = fn
        self.signals = signals
        self.setAutoDelete(True)

    def run(self) -> None:  # worker thread
        try:
            result = self.fn()
        except Exception as exc:  # delivered to the GUI as text
            logger.warning("Background job failed: %s", exc, exc_info=True)
            self.signals.failed.emit(redact(str(exc) if getattr(exc, "plain", False)
                                            else f"{type(exc).__name__}: {exc}"))
            return
        self.signals.done.emit(result)


_alive: set[_Signals] = set()
_pool: QThreadPool | None = None


def thread_pool() -> QThreadPool:
    global _pool
    if _pool is None:
        _pool = QThreadPool()
        _pool.setMaxThreadCount(6)
    return _pool


def run_bg(fn: Callable[[], Any], on_done: Callable[[Any], None] | None = None,
           on_error: Callable[[str], None] | None = None) -> None:
    """Run ``fn`` off the GUI thread; callbacks run on the GUI thread."""
    signals = _Signals()
    _alive.add(signals)

    def _finish(_: object = None) -> None:
        _alive.discard(signals)

    if on_done is not None:
        signals.done.connect(on_done)
    if on_error is not None:
        signals.failed.connect(on_error)
    signals.done.connect(_finish)
    signals.failed.connect(_finish)
    thread_pool().start(_Job(fn, signals))


class EventBridge(QObject):
    """EventBus -> Qt signal (queued onto the GUI thread)."""

    event = Signal(object)

    def __init__(self, bus: Any) -> None:
        super().__init__()
        self._unsubscribe = bus.subscribe(self._on_event)

    def _on_event(self, ev: Any) -> None:  # any thread
        self.event.emit(ev)

    def close(self) -> None:
        try:
            self._unsubscribe()
        except Exception:
            pass


class _Pending:
    __slots__ = ("request", "answer", "done")

    def __init__(self, request: Any) -> None:
        self.request = request
        self.answer = False
        self.done = threading.Event()


#: Parameter names as a person reads them; anything else is shown under its own name.
PARAM_TEXT = {"to": "Кому", "recipient": "Кому", "contact": "Кому", "text": "Текст", "message": "Текст",
              "caption": "Подпись", "path": "Путь", "source": "Откуда", "destination": "Куда", "url": "Адрес",
              "name": "Название", "command": "Команда", "action": "Действие", "file": "Файл", "files": "Файлы",
              "force": "Принудительно", "content": "Содержимое", "prompt": "Запрос", "folder": "Папка"}
RISK_TEXT = {"safe": "нулевой", "low": "низкий", "medium": "средний", "high": "высокий", "restricted": "очень высокий"}


def describe_request(request: Any) -> str:
    """Every argument of the action, readable: nothing is left out silently."""
    lines = []
    for key, value in (getattr(request, "arguments", {}) or {}).items():
        if isinstance(value, bool):
            value = tr("да") if value else tr("нет")
        elif not isinstance(value, str):
            try:
                value = json.dumps(value, ensure_ascii=False, default=str)
            except (TypeError, ValueError):
                value = str(value)
        lines.append(f"{tr(PARAM_TEXT.get(key, key))}: {value}")
    shown = redact("\n".join(lines))
    if len(shown) > 2500:
        shown = tr('{0}…\n(показано 2500 знаков из {1})', shown[:2500], len(shown))
    level = str(getattr(getattr(request, "permission", None), "value", ""))
    return tr('{0}\n\nИнструмент: {1}, риск: {2}', shown, request.tool_name, tr(RISK_TEXT.get(level, level))).strip()


class PermissionAsker(QObject):
    """Confirmation dialog usable from any thread."""

    _ask = Signal(object)

    def __init__(self, parent_widget: QWidget | None = None, timeout: float = 300.0) -> None:
        super().__init__()
        self._parent = parent_widget
        self._timeout = timeout
        self._ask.connect(self._show)
        #: Replaced in tests to auto-answer.
        self.auto_answer: bool | None = None
        #: Current style sheet of the dialog; without it the application's one is used.
        self.sheet: Callable[[], str] | None = None

    def __call__(self, request: Any) -> bool:
        if self.auto_answer is not None:
            return self.auto_answer
        pending = _Pending(request)
        app = QApplication.instance()
        if app is not None and QThread.currentThread() is app.thread():
            self._show(pending)
        else:
            self._ask.emit(pending)
            if not pending.done.wait(self._timeout):
                logger.warning("Permission request for %s timed out: denied", request.tool_name)
                return False
        return pending.answer

    @Slot(object)
    def _show(self, pending: _Pending) -> None:
        try:
            box = QMessageBox(self._parent)
            if self.sheet is not None:
                box.setStyleSheet(self.sheet())
            box.setWindowTitle(tr("Подтверждение действия"))
            box.setText(redact(pending.request.spoken or pending.request.description or tr("Выполнить действие?")))
            box.setInformativeText(describe_request(pending.request))
            for label in box.findChildren(QLabel):
                label.setTextFormat(Qt.TextFormat.PlainText)  # model text must not hide anything with markup
            question = box.findChild(QLabel, "qt_msgbox_label")
            if question is not None:
                question.setStyleSheet("font-size: 13pt; font-weight: 600;")
            allow = box.addButton(tr("Разрешить"), QMessageBox.ButtonRole.AcceptRole)
            allow.setObjectName("Primary")
            deny = box.addButton(tr("Отклонить"), QMessageBox.ButtonRole.RejectRole)
            box.setDefaultButton(deny)  # Enter pressed by accident approves nothing
            box.setEscapeButton(deny)
            box.exec()
            pending.answer = box.clickedButton() is allow
        finally:
            pending.done.set()
