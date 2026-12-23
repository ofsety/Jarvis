"""Memory page: every memory layer, viewable and editable by the user."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any, Callable

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QSplitter,
    QTabWidget,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from assistant.i18n import tr
from assistant.memory.models import MemoryEntry, MemoryType, Permanence
from assistant.memory.projects import NOTE_KINDS
from assistant.ui_qt.widgets import ask, current_key, fill_table, make_table, muted, short_time, title

if TYPE_CHECKING:  # pragma: no cover
    from assistant.app import App

NOTE_TITLES = {
    "decision": "решение", "milestone_done": "выполнено", "milestone_todo": "осталось",
    "error_solution": "ошибка/решение", "next_action": "следующий шаг", "tech": "технология", "note": "заметка",
}


def _buttons(*specs: tuple[str, Callable[[], None]] | tuple[str, Callable[[], None], str]) -> QHBoxLayout:
    row = QHBoxLayout()
    for spec in specs:
        btn = QPushButton(spec[0])
        btn.clicked.connect(spec[1])
        if len(spec) > 2:
            btn.setObjectName(spec[2])
        row.addWidget(btn)
    row.addStretch(1)
    return row


class FormDialog(QDialog):
    """Generic small form: fields = [(key, label, widget)]."""

    def __init__(self, parent: QWidget, caption: str, fields: list[tuple[str, str, QWidget]]) -> None:
        super().__init__(parent)
        self.setWindowTitle(caption)
        self.setMinimumWidth(460)
        self.fields = {key: widget for key, _, widget in fields}
        form = QFormLayout(self)
        for _, label, widget in fields:
            form.addRow(label, widget)
        box = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        box.accepted.connect(self.accept)
        box.rejected.connect(self.reject)
        form.addRow(box)

    def value(self, key: str) -> Any:
        w = self.fields[key]
        if isinstance(w, QPlainTextEdit):
            return w.toPlainText().strip()
        if isinstance(w, QLineEdit):
            return w.text().strip()
        if isinstance(w, QComboBox):
            return w.currentData() if w.currentData() is not None else w.currentText()
        if isinstance(w, QSpinBox):
            return w.value()
        return None


def _combo(items: list[tuple[str, str]], current: str = "") -> QComboBox:
    box = QComboBox()
    for value, label in items:
        box.addItem(label, value)
    if current:
        idx = box.findData(current)
        if idx >= 0:
            box.setCurrentIndex(idx)
    return box


def _text(value: str = "", height: int = 90) -> QPlainTextEdit:
    w = QPlainTextEdit(value)
    w.setFixedHeight(height)
    return w


class MemoryPage(QWidget):
    open_in_chat = Signal(str)
    resume_task = Signal(str)

    def __init__(self, app: App) -> None:
        super().__init__()
        self.app = app
        self.s = app.session
        self.tabs = QTabWidget()
        self.tabs.addTab(self._conversations_tab(), tr("Разговоры"))
        self.tabs.addTab(self._long_term_tab(), tr("Долговременная память"))
        self.tabs.addTab(self._projects_tab(), tr("Проекты"))
        self.tabs.addTab(self._tasks_tab(), tr("Задачи"))
        self.tabs.addTab(self._contacts_tab(), tr("Контакты"))
        self.tabs.addTab(self._checkpoints_tab(), "Checkpoints")
        self.tabs.currentChanged.connect(lambda _: self.refresh())
        layout = QVBoxLayout(self)
        layout.addWidget(title(tr("Память")))
        layout.addWidget(muted(tr("Всё, что ассистент помнит, видно и редактируется здесь. Обычные реплики "
                                  "в долговременную память не попадают — только явные предпочтения, инструкции и факты.")))
        layout.addWidget(self.tabs, 1)
        self.refresh()

    def showEvent(self, event: Any) -> None:  # noqa: N802
        self.refresh()
        super().showEvent(event)

    def refresh(self) -> None:
        index = self.tabs.currentIndex()
        [self._load_conversations, self._load_memories, self._load_projects, self._load_tasks,
         self._load_contacts, self._load_checkpoints][index]()

    # --- conversations -----------------------------------------------------

    def _conversations_tab(self) -> QWidget:
        self.conv_search = QLineEdit(placeholderText=tr("Поиск по названию и тексту…"))
        self.conv_search.textChanged.connect(lambda _: self._load_conversations())
        self.conv_table = make_table([tr("Название"), tr("Сообщений"), tr("Сжато до #"), tr("Обновлён")], stretch=0)
        self.conv_table.itemSelectionChanged.connect(self._show_conversation)
        self.conv_view = QTextBrowser()
        w = QWidget()
        v = QVBoxLayout(w)
        v.addWidget(self.conv_search)
        split = QSplitter(Qt.Orientation.Horizontal)
        split.addWidget(self.conv_table)
        split.addWidget(self.conv_view)
        split.setSizes([450, 550])
        v.addWidget(split, 1)
        v.addLayout(_buttons((tr("Открыть в чате"), self._conv_open), (tr("Удалить"), self._conv_delete, "Danger")))
        return w

    def _load_conversations(self) -> None:
        items = self.s.conversations.list(limit=300, query=self.conv_search.text().strip())
        fill_table(self.conv_table, [[c.title or tr("Без названия"), c.message_count, c.summary_upto or "",
                                      short_time(c.updated_at)] for c in items], keys=[c.id for c in items])

    def _show_conversation(self) -> None:
        cid = current_key(self.conv_table)
        if not cid:
            return
        info = self.s.conversations.get(cid)
        parts = []
        if info and not info.summary.is_empty:
            parts.append(tr("<h3>Сводка (для модели)</h3><pre style='white-space:pre-wrap'>")
                         + _esc(info.summary.render()) + "</pre>")
        parts.append(tr("<h3>Сообщения</h3>"))
        for m in self.s.conversations.messages(cid)[-200:]:
            star = " ★" if m.important else ""
            parts.append(f"<p><b>#{m.seq} {m.role}{star}</b> <span style='color:#777'>{short_time(m.created_at)}"
                         f" {m.model}</span><br>{_esc(m.content[:1500])}</p>")
        self.conv_view.setHtml("".join(parts))

    def _conv_open(self) -> None:
        cid = current_key(self.conv_table)
        if cid:
            self.open_in_chat.emit(cid)

    def _conv_delete(self) -> None:
        cid = current_key(self.conv_table)
        if cid and ask(self, tr("Удалить разговор и всю его историю?")):
            self.s.conversations.delete(cid)
            self._load_conversations()
            self.conv_view.clear()

    # --- long-term memory ------------------------------------------------------

    def _long_term_tab(self) -> QWidget:
        self.mem_search = QLineEdit(placeholderText=tr("Поиск…"))
        self.mem_search.textChanged.connect(lambda _: self._load_memories())
        self.mem_table = make_table([tr("Тип"), tr("Содержание"), tr("Хранение"), tr("Истекает"), tr("Источник"), tr("Создано")], stretch=1)
        self.mem_table.doubleClicked.connect(lambda _: self._mem_edit())
        w = QWidget()
        v = QVBoxLayout(w)
        v.addWidget(self.mem_search)
        v.addWidget(self.mem_table, 1)
        v.addLayout(_buttons((tr("Добавить"), self._mem_add), (tr("Изменить"), self._mem_edit),
                             (tr("Удалить"), self._mem_delete, "Danger")))
        return w

    def _load_memories(self) -> None:
        entries = self.s.memory.search(query=self.mem_search.text().strip(), limit=500)
        fill_table(self.mem_table, [[e.memory_type.value, e.content, tr("временно") if e.permanence is
                                     Permanence.TEMPORARY else tr("постоянно"),
                                     e.expires_at.astimezone().strftime("%d.%m.%Y") if e.expires_at else "",
                                     e.source, short_time(e.created_at.isoformat())] for e in entries],
                   keys=[e.entry_id for e in entries])

    def _mem_dialog(self, entry: MemoryEntry | None) -> FormDialog:
        types = [(t.value, t.value) for t in MemoryType if t is not MemoryType.CONVERSATION]
        ttl = QSpinBox()
        ttl.setRange(1, 365)
        ttl.setValue(7)
        if entry and entry.expires_at:
            ttl.setValue(max(1, (entry.expires_at - datetime.now(timezone.utc)).days or 1))
        return FormDialog(self, tr("Запись памяти"), [
            ("type", tr("Тип"), _combo(types, entry.memory_type.value if entry else "preference")),
            ("content", tr("Содержание"), _text(entry.content if entry else "")),
            ("permanence", tr("Хранение"), _combo([("permanent", tr("постоянно")), ("temporary", tr("временно"))],
                                              entry.permanence.value if entry else "permanent")),
            ("ttl", tr("Срок (дней, для временных)"), ttl),
        ])

    @staticmethod
    def _expiry(dlg: FormDialog) -> tuple[Permanence, datetime | None]:
        perm = Permanence(dlg.value("permanence"))
        expires = datetime.now(timezone.utc) + timedelta(days=int(dlg.value("ttl"))) \
            if perm is Permanence.TEMPORARY else None
        return perm, expires

    def _mem_add(self) -> None:
        dlg = self._mem_dialog(None)
        if dlg.exec() and dlg.value("content"):
            perm, expires = self._expiry(dlg)
            self.s.memory.store(MemoryEntry(dlg.value("content"), MemoryType(dlg.value("type")), source="user",
                                            permanence=perm, expires_at=expires))
            self._load_memories()

    def _mem_edit(self) -> None:
        eid = current_key(self.mem_table)
        entry = self.s.memory.get(eid) if eid else None
        if entry is None:
            return
        dlg = self._mem_dialog(entry)
        if dlg.exec() and dlg.value("content"):
            perm, expires = self._expiry(dlg)
            self.s.memory.update(eid, content=dlg.value("content"), memory_type=MemoryType(dlg.value("type")),
                                 permanence=perm, expires_at=expires)
            self._load_memories()

    def _mem_delete(self) -> None:
        eid = current_key(self.mem_table)
        if eid and ask(self, tr("Удалить запись из памяти?")):
            self.s.memory.delete(eid)
            self._load_memories()

    # --- projects ----------------------------------------------------------------

    def _projects_tab(self) -> QWidget:
        self.proj_table = make_table([tr("Проект"), tr("Путь"), tr("Технологии"), tr("Обновлён")], stretch=1)
        self.proj_table.itemSelectionChanged.connect(self._load_notes)
        self.note_table = make_table([tr("Тип"), tr("Заметка"), tr("Статус"), tr("Обновлена")], stretch=1)
        w = QWidget()
        v = QVBoxLayout(w)
        split = QSplitter(Qt.Orientation.Vertical)
        split.addWidget(self.proj_table)
        split.addWidget(self.note_table)
        v.addWidget(split, 1)
        v.addLayout(_buttons((tr("Новый проект"), self._proj_add), (tr("Изменить проект"), self._proj_edit),
                             (tr("Удалить проект"), self._proj_delete, "Danger"), (tr("Добавить заметку"), self._note_add),
                             (tr("Отметить выполненной"), self._note_done), (tr("Удалить заметку"), self._note_delete,
                                                                         "Danger")))
        return w

    def _load_projects(self) -> None:
        items = self.s.projects.list()
        fill_table(self.proj_table, [[p.name, p.path, ", ".join(p.technologies), short_time(p.updated_at)]
                                     for p in items], keys=[p.id for p in items])
        self._load_notes()

    def _load_notes(self) -> None:
        pid = current_key(self.proj_table)
        notes = self.s.projects.notes(pid) if pid else []
        fill_table(self.note_table, [[tr(NOTE_TITLES.get(n.kind, n.kind)), n.content, n.status,
                                      short_time(n.updated_at)] for n in notes], keys=[n.id for n in notes],
                   status_col=2)

    def _proj_dialog(self, project: Any = None) -> FormDialog:
        return FormDialog(self, tr("Проект"), [
            ("name", tr("Название"), QLineEdit(project.name if project else "")),
            ("path", tr("Папка"), QLineEdit(project.path if project else "")),
            ("tech", tr("Технологии (через запятую)"), QLineEdit(", ".join(project.technologies) if project else "")),
            ("aliases", tr("Другие названия (через запятую)"), QLineEdit(", ".join(project.aliases) if project else "")),
            ("description", tr("Описание"), _text(project.description if project else "", 70)),
        ])

    @staticmethod
    def _split(text: str) -> list[str]:
        return [t.strip() for t in text.split(",") if t.strip()]

    def _proj_add(self) -> None:
        dlg = self._proj_dialog()
        if dlg.exec() and dlg.value("name"):
            self.s.projects.upsert(dlg.value("name"), path=dlg.value("path"), description=dlg.value("description"),
                                   technologies=self._split(dlg.value("tech")),
                                   aliases=self._split(dlg.value("aliases")))
            self._load_projects()

    def _proj_edit(self) -> None:
        pid = current_key(self.proj_table)
        project = self.s.projects.get(pid) if pid else None
        if project is None:
            return
        dlg = self._proj_dialog(project)
        if dlg.exec() and dlg.value("name"):
            self.s.projects.update(pid, name=dlg.value("name"), path=dlg.value("path"),
                                   description=dlg.value("description"),
                                   technologies=self._split(dlg.value("tech")),
                                   aliases=self._split(dlg.value("aliases")))
            self._load_projects()

    def _proj_delete(self) -> None:
        pid = current_key(self.proj_table)
        if pid and ask(self, tr("Удалить проект и все его заметки?")):
            self.s.projects.delete(pid)
            self._load_projects()

    def _note_add(self) -> None:
        pid = current_key(self.proj_table)
        if not pid:
            return
        dlg = FormDialog(self, tr("Заметка проекта"), [
            ("kind", tr("Тип"), _combo([(k, tr(NOTE_TITLES.get(k, k))) for k in NOTE_KINDS], "note")),
            ("content", tr("Текст"), _text()),
        ])
        if dlg.exec() and dlg.value("content"):
            self.s.projects.add_note(pid, dlg.value("kind"), dlg.value("content"))
            self._load_notes()

    def _note_done(self) -> None:
        nid = current_key(self.note_table)
        if nid:
            self.s.projects.update_note(nid, status="done")
            self._load_notes()

    def _note_delete(self) -> None:
        nid = current_key(self.note_table)
        if nid and ask(self, tr("Удалить заметку?")):
            self.s.projects.delete_note(nid)
            self._load_notes()

    # --- tasks ---------------------------------------------------------------

    def _tasks_tab(self) -> QWidget:
        self.task_table = make_table([tr("Задача"), tr("Статус"), tr("Шаги"), tr("Следующее действие"), tr("Обновлена")], stretch=0)
        self.task_table.itemSelectionChanged.connect(self._show_task)
        self.task_view = QTextBrowser()
        w = QWidget()
        v = QVBoxLayout(w)
        split = QSplitter(Qt.Orientation.Horizontal)
        split.addWidget(self.task_table)
        split.addWidget(self.task_view)
        split.setSizes([550, 450])
        v.addWidget(split, 1)
        v.addLayout(_buttons((tr("Продолжить"), self._task_resume, "Primary"), (tr("Отменить"), self._task_cancel),
                             (tr("Удалить"), self._task_delete, "Danger")))
        return w

    def _load_tasks(self) -> None:
        tasks = self.s.tasks.list(limit=300)
        fill_table(self.task_table, [[t.title, t.status, f"{len(t.done_steps)}/{len(t.steps)}" if t.steps else "",
                                      t.next_action, short_time(t.updated_at)] for t in tasks],
                   keys=[t.id for t in tasks], status_col=1)

    def _show_task(self) -> None:
        tid = current_key(self.task_table)
        task = self.s.tasks.get(tid) if tid else None
        if task is None:
            return
        parts = [tr("<h3>{0}</h3><p>Статус: <b>{1}</b></p>", _esc(task.title), task.status)]
        if task.request:
            parts.append(tr("<p>Запрос: {0}</p>", _esc(task.request[:800])))
        if task.steps:
            marks = {"done": "✔", "failed": "✖", "skipped": "–"}
            parts.append(tr("<p>Шаги:<br>") + "<br>".join(f"{marks.get(st.status, '○')} {_esc(st.text)}"
                                                     for st in task.steps) + "</p>")
        actions = self.s.journal.for_task(task.id)
        if actions:
            parts.append(tr("<p>Журнал действий:<br>") + "<br>".join(_esc(a.short()) for a in actions[-30:]) + "</p>")
        cp = self.s.checkpoints.latest(task_id=task.id)
        if cp:
            parts.append(tr("<h4>Последний checkpoint ({0}, {1})</h4><pre "
                            "style='white-space:pre-wrap'>{2}</pre>",
                            short_time(cp.created_at), cp.reason, _esc(cp.render_handoff())))
        self.task_view.setHtml("".join(parts))

    def _task_resume(self) -> None:
        tid = current_key(self.task_table)
        task = self.s.tasks.get(tid) if tid else None
        if task and task.status in ("interrupted", "active", "failed"):
            self.resume_task.emit(tid)

    def _task_cancel(self) -> None:
        tid = current_key(self.task_table)
        if tid:
            self.s.tasks.set_status(tid, "cancelled")
            self._load_tasks()

    def _task_delete(self) -> None:
        tid = current_key(self.task_table)
        if tid and ask(self, tr("Удалить задачу? Журнал действий сохранится.")):
            self.s.tasks.delete(tid)
            self._load_tasks()
            self.task_view.clear()

    # --- contacts ----------------------------------------------------------------

    def _contacts_tab(self) -> QWidget:
        self.contact_table = make_table([tr("Имя"), tr("Приложение"), tr("Ник / адрес"), tr("Заметка"), tr("Источник")], stretch=3)
        self.contact_table.doubleClicked.connect(lambda _: self._contact_edit())
        w = QWidget()
        v = QVBoxLayout(w)
        v.addWidget(muted(tr("Ассистент отправляет сообщения только контактам, которых однозначно нашёл здесь; "
                             "при нескольких совпадениях он спросит, а адресата и текст покажет до отправки.")))
        v.addWidget(self.contact_table, 1)
        v.addLayout(_buttons((tr("Добавить"), self._contact_add), (tr("Изменить"), self._contact_edit),
                             (tr("Удалить"), self._contact_delete, "Danger")))
        return w

    def _load_contacts(self) -> None:
        items = self.s.contacts.list()
        fill_table(self.contact_table, [[c.name, c.app, c.username, c.note, c.source] for c in items],
                   keys=[c.id for c in items])

    def _contact_dialog(self, c: Any = None) -> FormDialog:
        return FormDialog(self, tr("Контакт"), [
            ("name", tr("Имя"), QLineEdit(c.name if c else "")),
            ("app", tr("Приложение"), _combo([("telegram", "Telegram"), ("discord", "Discord"),
                                          ("email", "E-mail"), ("other", tr("Другое"))], c.app if c else "telegram")),
            ("username", tr("Ник / адрес"), QLineEdit(c.username if c else "")),
            ("note", tr("Заметка"), QLineEdit(c.note if c else "")),
        ])

    def _contact_add(self) -> None:
        dlg = self._contact_dialog()
        if dlg.exec() and dlg.value("name") and dlg.value("username"):
            self.s.contacts.add(dlg.value("name"), dlg.value("app"), dlg.value("username"), dlg.value("note"))
            self._load_contacts()

    def _contact_edit(self) -> None:
        cid = current_key(self.contact_table)
        contact = next((c for c in self.s.contacts.list() if c.id == cid), None)
        if contact is None:
            return
        dlg = self._contact_dialog(contact)
        if dlg.exec() and dlg.value("name") and dlg.value("username"):
            self.s.contacts.update(cid, name=dlg.value("name"), app=dlg.value("app"),
                                   username=dlg.value("username"), note=dlg.value("note"))
            self._load_contacts()

    def _contact_delete(self) -> None:
        cid = current_key(self.contact_table)
        if cid and ask(self, tr("Удалить контакт?")):
            self.s.contacts.delete(cid)
            self._load_contacts()

    # --- checkpoints -----------------------------------------------------------

    def _checkpoints_tab(self) -> QWidget:
        self.cp_table = make_table([tr("Создан"), tr("Причина"), tr("Модель"), tr("Задача"), tr("Статус задачи")], stretch=3)
        self.cp_table.itemSelectionChanged.connect(self._show_checkpoint)
        self.cp_view = QTextBrowser()
        w = QWidget()
        v = QVBoxLayout(w)
        v.addWidget(muted(tr("Checkpoint — снимок состояния работы. При смене модели или перезапуске следующая "
                             "модель получает его вместе с историей и продолжает с того же места.")))
        split = QSplitter(Qt.Orientation.Horizontal)
        split.addWidget(self.cp_table)
        split.addWidget(self.cp_view)
        v.addWidget(split, 1)
        return w

    def _load_checkpoints(self) -> None:
        cps = self.s.checkpoints.list(limit=200)
        self._cps = {cp.id: cp for cp in cps}
        fill_table(self.cp_table, [[short_time(cp.created_at), cp.reason, cp.provider, cp.task_title,
                                    cp.task_status] for cp in cps], keys=[cp.id for cp in cps], status_col=4)

    def _show_checkpoint(self) -> None:
        cp = getattr(self, "_cps", {}).get(current_key(self.cp_table))
        if cp is None:
            return
        body = cp.render_handoff()
        if cp.summary:
            body = tr("СВОДКА:\n") + cp.summary + "\n\n" + body
        self.cp_view.setHtml(f"<pre style='white-space:pre-wrap'>{_esc(body)}</pre>")


def _esc(text: str) -> str:
    import html

    return html.escape(text or "").replace("\n", "<br>")
