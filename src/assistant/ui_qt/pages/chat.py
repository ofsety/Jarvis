"""Chat page: conversations, transcript, input, voice, stop, task resume banner.

A page of its own, laid out for long conversations: the header carries the
conversation title, Jarvis' state, the model selector, the microphone and
«Стоп» (stops generation and speech). The Home page never shows the chat.
"""
from __future__ import annotations

import html
import re
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from assistant.i18n import tr
from assistant.ui_qt.bridge import run_bg
from assistant.ui_qt.widgets import ask, muted, short_time

if TYPE_CHECKING:  # pragma: no cover
    from assistant.app import App

_CODE_RE = re.compile(r"```[a-zA-Z0-9_+-]*\n?(.*?)```", re.DOTALL)


def render_markdown(text: str) -> str:
    """Tiny, safe markdown: code blocks, inline code, bold, line breaks."""
    blocks: list[str] = []

    def _stash(m: re.Match[str]) -> str:
        blocks.append(f"<pre style='background:#f4f4f4;padding:8px;border-radius:6px'>"
                      f"{html.escape(m.group(1))}</pre>")
        return f"\x00{len(blocks) - 1}\x00"

    text = _CODE_RE.sub(_stash, text or "")
    out = html.escape(text)
    out = re.sub(r"`([^`\n]+)`", r"<code style='background:#f4f4f4'>\1</code>", out)
    out = re.sub(r"\*\*([^*\n]+)\*\*", r"<b>\1</b>", out)
    out = out.replace("\n", "<br>")
    return re.sub("\x00(\\d+)\x00", lambda m: blocks[int(m.group(1))], out)


STATE_LABELS = {
    "idle": ("Готов", "#3fb950"), "off": ("Готов", "#3fb950"), "hotkey_only": ("Готов", "#3fb950"),
    "armed": ("Жду «Джарвис»", "#d29922"), "recording": ("Слушаю", "#ff6b6b"),
    "continuation": ("Слушаю продолжение", "#ff6b6b"), "confirming": ("Жду «да» / «нет»", "#e3a530"),
    "transcribing": ("Распознаю", "#a371f7"), "thinking": ("Думаю", "#a371f7"), "speaking": ("Говорю", "#3fb950"),
    "error": ("Ошибка голоса", "#8b949e"),
}


#: A Windows file path in a tool result (after JSON's "\\" became "\").
_PATH_RE = re.compile(r"(?<![\w/])([A-Za-z]:\\[^\"'<>|*?\n]+?\.[A-Za-z0-9]{1,6})(?=[\"',\s}\]]|$)")


def tool_line(tool: str, content: str) -> str:
    """A tool result in the transcript: name, short preview, files as links (attachments)."""
    import json as _json
    from urllib.parse import quote

    status = "✔"
    preview = content
    try:
        data = _json.loads(content)
        if isinstance(data, dict):
            if data.get("status") == "error" or data.get("error"):
                status = "✖"
            preview = _json.dumps(data.get("data", data), ensure_ascii=False)
    except (ValueError, TypeError):
        pass
    files = []
    for m in _PATH_RE.finditer(content.replace("\\\\", "\\")):
        path = m.group(1)
        if path not in files:
            files.append(path)
    links = "".join(
        f"<br>📎 <a style='color:#000000' href='file:///{quote(p.replace(chr(92), '/'), safe=':/')}'>{html.escape(p)}</a>"
        for p in files[:5])
    short = html.escape(preview[:300]) + ("…" if len(preview) > 300 else "")
    color = "#f85149" if status == "✖" else "#8b949e"
    return (f"<div style='color:{color};font-size:9pt;margin:2px 0 2px 24px'>🔧 {status} <b>{html.escape(tool)}</b>: "
            f"{short}{links}</div>")


class ChatPage(QWidget):
    #: Emitted after each completed request (other pages refresh).
    changed = Signal()
    #: «🎙» pressed: the window starts listening (voice answers land in this chat).
    listen_requested = Signal()
    #: A request started, finished or failed; the conversation shown changed.
    updated = Signal()

    def __init__(self, app: App, ui_state: Any = None) -> None:
        super().__init__()
        self.app = app
        self.ui = ui_state
        self.busy = False
        #: Text of the running request and the last failure (read by the web page).
        self.pending = ""
        self.last_error = ""
        self.accent = getattr(ui_state, "accent", "#ff3d8b")

        # --- left: conversations ---------------------------------------
        self.search = QLineEdit(placeholderText=tr("Поиск по разговорам…"))
        self.search.textChanged.connect(self.refresh_list)
        self.list = QListWidget()
        self.list.setWordWrap(True)
        self.list.setSpacing(3)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.list.itemClicked.connect(self._open_selected)
        new_btn = QPushButton(tr("Новый разговор"))
        new_btn.clicked.connect(self.new_conversation)
        rename_btn = QPushButton(tr("Переименовать"))
        rename_btn.clicked.connect(self._rename)
        del_btn = QPushButton(tr("Удалить"))
        del_btn.setObjectName("Danger")
        del_btn.clicked.connect(self._delete)
        left = QWidget()
        lv = QVBoxLayout(left)
        lv.setContentsMargins(0, 0, 0, 0)
        lv.addWidget(new_btn)
        lv.addWidget(self.search)
        lv.addWidget(self.list, 1)
        row = QHBoxLayout()
        row.addWidget(rename_btn)
        row.addWidget(del_btn)
        lv.addLayout(row)

        # --- right: transcript + input -------------------------------------
        self.banner = QFrame()
        self.banner.setObjectName("Banner")
        bl = QHBoxLayout(self.banner)
        self.banner_label = QLabel()
        self.banner_label.setWordWrap(True)
        resume_btn = QPushButton(tr("Продолжить задачу"))
        resume_btn.setObjectName("Primary")
        resume_btn.clicked.connect(self._resume)
        dismiss_btn = QPushButton(tr("Отменить задачу"))
        dismiss_btn.clicked.connect(self._dismiss_task)
        bl.addWidget(self.banner_label, 1)
        bl.addWidget(resume_btn)
        bl.addWidget(dismiss_btn)
        self.banner.hide()
        self._banner_task: str | None = None

        self.view = QTextBrowser()
        self.view.setOpenExternalLinks(True)
        self.input = QPlainTextEdit(placeholderText=tr("Сообщение… (Ctrl+Enter — отправить)"))
        self.input.setFixedHeight(90)
        self.send_btn = QPushButton(tr("Отправить"))
        self.send_btn.setObjectName("Primary")
        self.send_btn.clicked.connect(self.send)
        self.speak_box = QCheckBox(tr("Озвучивать ответы"))
        self.status = muted("")
        QShortcut(QKeySequence("Ctrl+Return"), self.input, activated=self.send)

        # --- header: title, state, model, mic, stop ------------------------------
        self.header = QFrame()
        self.header.setObjectName("ChatHeader")
        hl = QHBoxLayout(self.header)
        hl.setContentsMargins(12, 6, 8, 6)
        self.conv_title = QLabel(tr("Новый разговор"))
        self.conv_title.setObjectName("CardTitle")
        self.state_dot = QLabel("●")
        self.state_text = muted(tr("Готов"))
        self.mic_btn = QPushButton(tr("🎙  Говорить"))
        self.mic_btn.setToolTip(tr("Сказать голосом (то же, что Win+Alt); ответ появится здесь"))
        self.mic_btn.clicked.connect(self.listen_requested.emit)
        self.header_stop = QPushButton(tr("■  Стоп"))
        self.header_stop.setObjectName("Danger")
        self.header_stop.setToolTip(tr("Остановить ответ модели и речь"))
        self.header_stop.clicked.connect(self.stop)
        hl.addWidget(self.conv_title, 1)
        hl.addWidget(self.state_dot)
        hl.addWidget(self.state_text)
        hl.addSpacing(12)
        if ui_state is not None:
            from assistant.ui_qt.widgets import ModelSelector

            self.models = ModelSelector(ui_state)
            hl.addWidget(muted(tr("Модель:")))
            hl.addWidget(self.models)
            ui_state.activity.connect(self.set_activity)
            ui_state.accent_changed.connect(self._accent_changed)
        hl.addWidget(self.mic_btn)
        hl.addWidget(self.header_stop)
        self.set_activity("idle")

        right = QWidget()
        rv = QVBoxLayout(right)
        rv.setContentsMargins(0, 0, 0, 0)
        rv.addWidget(self.header)
        rv.addWidget(self.banner)
        rv.addWidget(self.view, 1)
        rv.addWidget(self.input)
        controls = QHBoxLayout()
        controls.addWidget(self.status, 1)
        controls.addWidget(self.speak_box)
        controls.addWidget(self.send_btn)
        rv.addLayout(controls)

        split = QSplitter(Qt.Orientation.Horizontal)
        split.addWidget(left)
        split.addWidget(right)
        split.setStretchFactor(1, 1)
        split.setSizes([250, 900])
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(split)

        self.refresh_list()
        self.render()
        self.refresh_banner()

    # --- state indicator -------------------------------------------------

    def set_activity(self, state: str) -> None:
        if self.busy and state in ("idle", "off", "hotkey_only", "armed"):
            state = "thinking"  # a typed request is still running
        label, color = STATE_LABELS.get(state, STATE_LABELS["idle"])
        label = tr(label)
        self.state_dot.setStyleSheet(f"color: {color}; background: transparent;")
        self.state_text.setText(label)

    def _accent_changed(self, color: str) -> None:
        self.accent = color
        self.render()

    # --- conversations ---------------------------------------------------

    def refresh_list(self) -> None:
        s = self.app.session
        self.list.clear()
        for info in s.conversations.list(limit=200, query=self.search.text().strip()):
            name = (info.title or tr("Без названия")).strip().replace("\n", " ")
            name = name if len(name) <= 42 else name[:41] + "…"
            item = QListWidgetItem(tr("{0}\n{1} · {2} сообщ.",
                                      name, short_time(info.updated_at), info.message_count))
            item.setData(Qt.ItemDataRole.UserRole, info.id)
            self.list.addItem(item)
            if info.id == s.conversation_id:
                item.setSelected(True)

    def _open_selected(self, item: QListWidgetItem) -> None:
        if self.busy:
            return
        cid = item.data(Qt.ItemDataRole.UserRole)
        self.open_conversation(cid)

    def open_conversation(self, cid: str) -> None:
        if self.app.agent.open_conversation(cid):
            self.last_error = ""
            self.render()
            self.refresh_banner()
            self.updated.emit()

    def new_conversation(self) -> None:
        if self.busy:
            return
        self.app.agent.new_conversation()
        self.last_error = ""
        self.refresh_list()
        self.render()
        self.refresh_banner()
        self.updated.emit()

    def _rename(self) -> None:
        item = self.list.currentItem()
        if item is None:
            return
        cid = item.data(Qt.ItemDataRole.UserRole)
        info = self.app.session.conversations.get(cid)
        text, ok = QInputDialog.getText(self, tr("Переименовать"), tr("Название:"), text=info.title if info else "")
        if ok and text.strip():
            self.app.session.conversations.rename(cid, text.strip())
            self.refresh_list()

    def _delete(self) -> None:
        item = self.list.currentItem()
        if item is None or self.busy:
            return
        cid = item.data(Qt.ItemDataRole.UserRole)
        if not ask(self, tr("Удалить разговор вместе с историей? Это действие необратимо.")):
            return
        self.app.session.conversations.delete(cid)
        if cid == self.app.session.conversation_id:
            self.app.agent.new_conversation()
        self.refresh_list()
        self.render()

    # --- transcript ------------------------------------------------------

    def render(self, pending: str = "") -> None:
        s = self.app.session
        parts: list[str] = []
        info = s.conversations.get(s.conversation_id) if s.conversation_id else None
        self.conv_title.setText(((info.title if info else "") or tr("Новый разговор")).strip()[:80])
        if s.conversation_id:
            if info and info.summary_upto:
                parts.append(tr("<p style='color:#8b949e'><i>Ранние сообщения (до #{0}) сжаты в сводку "
                                "для модели; оригиналы сохранены и показаны ниже.</i></p>",
                                info.summary_upto))
            for m in s.conversations.messages(s.conversation_id):
                parts.append(self._bubble(m.role, m.content, m.model, m.name or "",
                                          bool(m.tool_calls), m.created_at, self.accent))
        if pending:
            parts.append(self._bubble("user", pending, "", "", False, "", self.accent))
        if not parts:
            parts.append(tr("<p style='color:#8b949e'>Начните разговор. Ключи API читаются из "
                            "~/.config/jarvis/secrets.env; рискованные действия требуют подтверждения.</p>"))
        self.view.setHtml("".join(parts))
        bar = self.view.verticalScrollBar()
        bar.setValue(bar.maximum())

    @staticmethod
    def _bubble(role: str, content: str, model: str, tool: str, has_calls: bool, ts: str,
                accent: str = "#ff3d8b") -> str:
        from assistant.ui_qt.style import BACKGROUND, mix

        when = short_time(ts)
        if role == "tool":
            return tool_line(tool, content or "")
        if role == "assistant" and has_calls and not (content or "").strip():
            return ""
        if role == "user":
            head = tr("<span style='color:{0}'><b>Вы</b></span> <span style='color:#666'>{1}</span>",
                      accent, when)
            bg = mix(accent, BACKGROUND, 0.84)
        else:
            tag = f" · {html.escape(model)}" if model else ""
            head = (f"<span style='color:#000000'><b>Jarvis</b></span> "
                    f"<span style='color:#666'>{when}{tag}</span>")
            bg = "#f6f6f6"
        return (f"<div style='background:{bg};border-radius:8px;padding:8px;margin:6px 0'>"
                f"{head}<br>{render_markdown(content)}</div>")

    # --- sending ---------------------------------------------------------

    def send(self, text: str | None = None) -> None:
        message = (text if isinstance(text, str) else self.input.toPlainText()).strip()
        if not message or self.busy:
            return
        self.input.clear()
        self._start(lambda: self.app.agent.process_message(message), pending=message)

    def _start(self, fn: Any, pending: str = "") -> None:
        self.busy = True
        self.pending, self.last_error = pending, ""
        self.send_btn.setEnabled(False)
        self.status.setText(tr("Думаю…"))
        self.set_activity("thinking")
        self.render(pending=pending)
        self.updated.emit()
        run_bg(fn, self._done, self._failed)

    def _done(self, result: Any) -> None:
        self.busy = False
        self.set_activity(getattr(self.ui, "state", "idle"))
        self.send_btn.setEnabled(True)
        tools = len(getattr(result, "tool_calls", []) or [])
        model = getattr(result, "model_used", "")
        note = tr("Ответила {0}", model) + (tr(", инструментов: {0}", tools) if tools else "")
        if not getattr(result, "success", True):
            if getattr(result, "error", "") == "cancelled":
                note = tr("Остановлено")
            else:
                note = tr("Ошибка: {0}", getattr(result, "error", ""))[:200]
                self.last_error = str(getattr(result, "error", ""))[:300]
        self.status.setText(note)
        self.render()
        self.refresh_list()
        self.refresh_banner()
        self.changed.emit()
        self.updated.emit()
        if self.speak_box.isChecked() and getattr(result, "response", "") and getattr(result, "success", True):
            self._read_aloud(result.response)

    def _read_aloud(self, text: str) -> None:
        before = getattr(self.ui, "state", "idle")
        if self.ui is not None:
            self.ui.set_activity("speaking")

        def finished(error: str = "") -> None:
            if self.ui is not None and self.ui.state == "speaking":
                self.ui.set_activity(before)
            if error:
                self.status.setText(tr("Озвучка не удалась: {0}", error))

        run_bg(lambda: self.app.voice_channel().speak(text, block=True), lambda _r: finished(), finished)

    def _failed(self, error: str) -> None:
        self.busy = False
        self.set_activity(getattr(self.ui, "state", "idle"))
        self.send_btn.setEnabled(True)
        self.status.setText(tr("Ошибка: {0}", error))
        self.last_error = error[:300]
        self.render()
        self.updated.emit()

    def stop(self) -> None:
        self.app.agent.cancel()
        try:
            if self.app._voice is not None:
                self.app._voice.stop_speaking()
        except Exception:
            pass
        self.status.setText(tr("Останавливаю…"))

    # --- interrupted task banner ---------------------------------------

    def refresh_banner(self) -> None:
        tasks = [t for t in self.app.session.tasks.open_tasks() if t.status == "interrupted"]
        if not tasks:
            self.banner.hide()
            self._banner_task = None
            return
        task = tasks[0]
        self._banner_task = task.id
        done = len(task.done_steps)
        total = len(task.steps)
        steps = tr(" · шагов {0}/{1}", done, total) if total else ""
        nxt = tr("<br>Следующее действие: {0}", html.escape(task.next_action)) if task.next_action else ""
        more = tr(" (ещё {0})", len(tasks) - 1) if len(tasks) > 1 else ""
        self.banner_label.setText(tr("<b>Незавершённая задача{0}:</b> {1}{2}{3}",
                                     more, html.escape(task.title), steps, nxt))
        self.banner.show()

    def resume_task(self, task_id: str) -> None:
        if self.busy:
            return
        self._start(lambda: self.app.agent.resume_task(task_id))

    def _resume(self) -> None:
        if self._banner_task:
            task = self.app.session.tasks.get(self._banner_task)
            if task and task.conversation_id:
                self.app.agent.open_conversation(task.conversation_id)
            self.resume_task(self._banner_task)

    def _dismiss_task(self) -> None:
        if self._banner_task and ask(self, tr("Отменить незавершённую задачу? Её состояние останется в истории.")):
            self.app.session.tasks.set_status(self._banner_task, "cancelled")
            self.refresh_banner()
            self.changed.emit()
