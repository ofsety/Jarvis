"""Activity page: live feed of LLM switches, API errors, compaction, checkpoints…"""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

from PySide6.QtWidgets import QComboBox, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from assistant.core.events import KINDS
from assistant.i18n import tr
from assistant.ui_qt.widgets import fill_table, make_table, muted, short_time, title

if TYPE_CHECKING:  # pragma: no cover
    from assistant.app import App
    from assistant.core.events import Event


class ActivityPage(QWidget):
    def __init__(self, app: App) -> None:
        super().__init__()
        self.app = app
        self.filter = QComboBox()
        self.filter.addItem(tr("Все события"), "")
        for kind, label in ((k, tr(v)) for k, v in KINDS.items()):
            self.filter.addItem(label, kind)
        self.filter.currentIndexChanged.connect(lambda _: self.reload())
        self.table = make_table([tr("Время"), tr("Событие"), tr("Сообщение")], stretch=2)
        self.task = QLabel()
        self.task.setWordWrap(True)
        stop = QPushButton(tr("Остановить текущую задачу"))
        stop.setObjectName("Danger")
        stop.clicked.connect(self.app.agent.cancel)

        head = QHBoxLayout()
        head.addWidget(title(tr("Активность")))
        head.addStretch(1)
        head.addWidget(self.filter)
        task_row = QHBoxLayout()
        task_row.addWidget(self.task, 1)
        task_row.addWidget(stop)
        layout = QVBoxLayout(self)
        layout.addLayout(head)
        layout.addWidget(muted(tr("Переключения моделей, ошибки API, статусы ключей, сжатие контекста, checkpoints, "
                                  "восстановление задач, вызовы инструментов и заблокированные повторы.")))
        layout.addLayout(task_row)
        layout.addWidget(self.table, 1)
        self._events: list[Event] = []
        self.reload()

    def reload(self) -> None:
        kind = self.filter.currentData() or ""
        self._events = self.app.events.history(limit=500, kinds=(kind,) if kind else ())
        self._render()

    def on_event(self, ev: Event) -> None:
        """Slot for EventBridge.event (GUI thread)."""
        if ev.kind == "tool_done":  # live indicator only, not part of the history
            return
        kind = self.filter.currentData() or ""
        if not kind or ev.kind == kind:
            self._events.insert(0, ev)
            del self._events[500:]
            if self.isVisible():
                self._render()
        if ev.kind.startswith("task") or ev.kind == "checkpoint":
            self._render_task()

    def showEvent(self, event: Any) -> None:  # noqa: N802
        self._render()
        super().showEvent(event)

    def _render(self) -> None:
        fill_table(self.table, [[short_time(e.created_at), e.title, e.message] for e in self._events])
        self._render_task()

    def _render_task(self) -> None:
        task = self.app.session.current_task()
        if task is None:
            open_tasks = self.app.session.tasks.open_tasks()
            self.task.setText(tr("Текущей задачи нет. Незавершённых: {0}.", len(open_tasks)) if open_tasks
                              else tr("Текущей задачи нет."))
            return
        steps = tr(", шагов {0}/{1}", len(task.done_steps), len(task.steps)) if task.steps else ""
        self.task.setText(tr("Текущая задача: <b>{0}</b> [{1}{2}]", task.title, task.status, steps)
                          + (tr(" — далее: {0}", task.next_action) if task.next_action else ""))
