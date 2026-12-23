"""Home: the landing page and control center (no chat here).

Welcome + scene, model and quotas, language and voice, quick actions,
sections and appearance. Everything that talks goes to the Chat page: a
quick action only *asks* the window to send a prompt there and switch.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from assistant.i18n import LANGUAGES, tr
from assistant.ui_qt.bridge import run_bg
from assistant.ui_qt.scene import SphereScene
from assistant.ui_qt.state import VISUAL_MODES
from assistant.ui_qt.style import ACCENTS
from assistant.ui_qt.widgets import ModelSelector, muted

if TYPE_CHECKING:  # pragma: no cover
    from assistant.app import App
    from assistant.ui_qt.state import UiState

#: (label, prompt sent to the Chat page)
QUICK_ACTIONS = (
    ("✉  Что пришло в Telegram?", "Что пришло в Telegram? Перескажи коротко."),
    ("☀  Погода", "Какая погода сегодня и завтра?"),
    ("⏰  Мои напоминания", "Какие у меня напоминания и таймеры?"),
    ("🖥  Что на экране?", "Что у меня сейчас на экране?"),
    ("♫  Что играет?", "Что сейчас играет в Spotify?"),
    ("⚙  Состояние компьютера", "Как себя чувствует компьютер: процессор, память, диск, батарея?"),
)
#: (label, section name in the window)
SECTION_LINKS = (
    ("Голос", "Голос"), ("AI-провайдеры", "AI-провайдеры"), ("Инструменты", "Инструменты"),
    ("Память", "Память"), ("Активность", "Активность"), ("Логи", "Логи"),
)
STATE_TEXT = {
    "idle": "Готов. Скажите «Джарвис» или нажмите Win+Alt.", "off": "Голосовая активация выключена: Win+Alt — говорить.",
    "hotkey_only": "Win+Alt — говорить.", "armed": "Жду «Джарвис»…", "recording": "Слушаю…",
    "continuation": "Слушаю продолжение…", "confirming": "Жду «да» или «нет»…", "transcribing": "Распознаю…",
    "thinking": "Думаю…", "speaking": "Говорю…", "error": "Ошибка голоса — подробности на странице «Голос».",
}


def greeting(now: datetime | None = None) -> str:
    hour = (now or datetime.now()).hour
    if 5 <= hour < 12:
        return tr("Доброе утро")
    if 12 <= hour < 18:
        return tr("Добрый день")
    if 18 <= hour < 23:
        return tr("Добрый вечер")
    return tr("Доброй ночи")


def card(title_text: str) -> tuple[QFrame, QVBoxLayout]:
    frame = QFrame()
    frame.setObjectName("Card")
    lay = QVBoxLayout(frame)
    lay.setContentsMargins(14, 12, 14, 12)
    lay.setSpacing(8)
    head = QLabel(title_text)
    head.setObjectName("CardTitle")
    lay.addWidget(head)
    return frame, lay


def replies_today(app: App) -> dict[str, int]:
    """Assistant replies since local midnight, per model (from the conversation store)."""
    midnight = datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0)
    since = midnight.astimezone(timezone.utc).isoformat(timespec="seconds")
    try:
        rows = app.db.execute(
            "SELECT model, COUNT(*) FROM messages WHERE role = 'assistant' AND created_at >= ? AND model != '' "
            "GROUP BY model ORDER BY COUNT(*) DESC", (since,)).fetchall()
    except Exception:
        return {}
    return {str(m): int(n) for m, n in rows}


def quota_rows(app: App) -> list[dict[str, Any]]:
    """Per provider: usable keys, cooling/invalid, remaining requests/tokens when the API reports them."""
    out = []
    for name, pool in app.providers.pools.items():
        snap = pool.snapshot()
        statuses = [str(k["status"]) for k in snap]
        req = [k["remaining_requests"] for k in snap if k["remaining_requests"] is not None]
        tok = [k["remaining_tokens"] for k in snap if k["remaining_tokens"] is not None]
        out.append({
            "provider": name, "keys": len(snap), "ok": statuses.count("ok"),
            "cooling": statuses.count("cooling"), "bad": sum(s in ("invalid", "exhausted") for s in statuses),
            "requests": sum(int(x) for x in req) if req else None,
            "tokens": sum(int(x) for x in tok) if tok else None,
            "used": sum(int(k["successes"]) for k in snap),
        })
    return out


def agenda_text(app: App) -> str:
    """«Ближайшее: позвонить маме — сегодня в 19:30» from the reminder store (no network)."""
    tool = app.registry.get("reminder")
    store = getattr(tool, "store", None)
    if store is None:
        return ""
    from assistant.tools.reminders import spoken_due

    items = store.list()
    if not items:
        return tr("Напоминаний нет. Скажите: «Джарвис, напомни через час…»")
    first = items[0]
    more = tr(" · всего {0}", len(items)) if len(items) > 1 else ""
    return tr("⏰ Ближайшее: {0} — {1}{2}", first.text, spoken_due(first.due_dt, store.now()), more)


class HomePage(QWidget):
    #: section name to open
    navigate = Signal(str)
    #: prompt to send on the Chat page
    ask = Signal(str)
    listen = Signal()
    new_chat = Signal()
    toggle_wake = Signal()

    def __init__(self, app: App, ui_state: UiState) -> None:
        super().__init__()
        self.app = app
        self.ui = ui_state
        self._voices_loaded = False

        content = QWidget()
        page = QVBoxLayout(content)
        page.setContentsMargins(4, 4, 4, 4)
        page.setSpacing(12)
        page.addWidget(self._hero())

        grid = QGridLayout()
        grid.setSpacing(12)
        grid.addWidget(self._model_card(), 0, 0)
        grid.addWidget(self._quota_card(), 0, 1)
        grid.addWidget(self._voice_card(), 0, 2)
        grid.addWidget(self._actions_card(), 1, 0, 1, 2)
        grid.addWidget(self._appearance_card(), 1, 2)
        grid.addWidget(self._sections_card(), 2, 0, 1, 3)
        for col in range(3):
            grid.setColumnStretch(col, 1)
        page.addLayout(grid)
        page.addStretch(1)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setWidget(content)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(scroll)

        ui_state.accent_changed.connect(self.scene.set_accent)
        ui_state.visual_changed.connect(self._apply_visual)
        ui_state.activity.connect(self.set_activity)
        ui_state.model_changed.connect(lambda _ref: self.refresh())
        self._apply_visual(ui_state.visual)

        self.timer = QTimer(self)
        self.timer.setInterval(4000)
        self.timer.timeout.connect(self.refresh)
        self.refresh()

    # --- sections ----------------------------------------------------------

    def _hero(self) -> QFrame:
        frame = QFrame()
        frame.setObjectName("HeroCard")
        row = QHBoxLayout(frame)
        row.setContentsMargins(22, 18, 22, 18)
        left = QVBoxLayout()
        self.hello = QLabel()
        self.hello.setObjectName("Hero")
        self.state_label = QLabel(tr(STATE_TEXT["idle"]))
        self.state_label.setObjectName("Accent")
        self.state_label.setWordWrap(True)
        hint = muted(tr("Win+Alt — говорить · Win+Alt+Ctrl — открыть и говорить · «Джарвис» — голосом"))
        hint.setWordWrap(True)
        buttons = QHBoxLayout()
        talk = QPushButton(tr("🎙  Говорить"))
        talk.setObjectName("Primary")
        talk.clicked.connect(self.listen.emit)
        chat = QPushButton(tr("Открыть чат"))
        chat.clicked.connect(lambda: self.navigate.emit("Чат"))
        new = QPushButton(tr("Новый разговор"))
        new.clicked.connect(self.new_chat.emit)
        for b in (talk, chat, new):
            buttons.addWidget(b)
        buttons.addStretch(1)
        self.agenda = QLabel()
        self.agenda.setWordWrap(True)
        left.addWidget(self.hello)
        left.addWidget(self.state_label)
        left.addWidget(hint)
        left.addSpacing(6)
        left.addWidget(self.agenda)
        left.addStretch(1)
        left.addLayout(buttons)
        self.scene = SphereScene(self.ui.accent)
        self.scene.setFixedSize(230, 200)
        row.addLayout(left, 1)
        row.addWidget(self.scene, 0, Qt.AlignmentFlag.AlignVCenter)
        return frame

    def _model_card(self) -> QFrame:
        frame, lay = card(tr("Модель"))
        self.model_now = QLabel()
        self.model_now.setObjectName("Accent")
        self.model_now.setWordWrap(True)
        self.models = ModelSelector(self.ui)
        self.chain_info = muted("")
        self.chain_info.setWordWrap(True)
        more = QPushButton(tr("Цепочка и ключи…"))
        more.clicked.connect(lambda: self.navigate.emit("AI-провайдеры"))
        lay.addWidget(muted(tr("Последний ответ")))
        lay.addWidget(self.model_now)
        lay.addWidget(muted(tr("Основная модель")))
        lay.addWidget(self.models)
        lay.addWidget(self.chain_info)
        lay.addStretch(1)
        lay.addWidget(more)
        return frame

    def _quota_card(self) -> QFrame:
        frame, lay = card(tr("Квоты API"))
        self.quota_box = QVBoxLayout()
        self.quota_box.setSpacing(6)
        lay.addLayout(self.quota_box)
        self.today = muted("")
        self.today.setWordWrap(True)
        lay.addWidget(self.today)
        lay.addStretch(1)
        lay.addWidget(muted(tr("Бесплатные лимиты. Остаток — как его сообщает API после запроса.")))
        return frame

    def _voice_card(self) -> QFrame:
        frame, lay = card(tr("Язык и голос"))
        self.lang = QComboBox()
        for code, name in LANGUAGES:
            self.lang.addItem(name, code)
        self.lang.setCurrentIndex(max(0, self.lang.findData(self.app.lang)))
        self.lang.currentIndexChanged.connect(self._lang_changed)
        self.voice = QComboBox()
        self.voice.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.voice.setMinimumContentsLength(18)
        self._fill_voices([])
        self.voice.currentIndexChanged.connect(self._voice_changed)
        self.voice_info = muted("")
        self.voice_info.setWordWrap(True)
        self.wake = QCheckBox(tr("Голосовая активация («Джарвис»)"))
        self.wake.toggled.connect(lambda _on: self.toggle_wake.emit())
        more = QPushButton(tr("Микрофон и голос…"))
        more.clicked.connect(lambda: self.navigate.emit("Голос"))
        lay.addWidget(muted(tr("Язык ответов")))
        lay.addWidget(self.lang)
        lay.addWidget(muted(tr("Голос Jarvis (Cartesia)")))
        lay.addWidget(self.voice)
        lay.addWidget(self.voice_info)
        lay.addWidget(self.wake)
        lay.addStretch(1)
        lay.addWidget(more)
        return frame

    def _actions_card(self) -> QFrame:
        frame, lay = card(tr("Быстрые действия"))
        grid = QGridLayout()
        grid.setSpacing(8)
        for i, (label, prompt) in enumerate((tr(a), tr(b)) for a, b in QUICK_ACTIONS):
            b = QPushButton(tr(label))
            b.setObjectName("Action")
            b.setToolTip(tr("Спросить в чате: «{0}»", prompt))
            b.clicked.connect(lambda _=False, p=prompt: self.ask.emit(p))
            grid.addWidget(b, i // 2, i % 2)
        lay.addLayout(grid)
        lay.addWidget(muted(tr("Ответ появится в чате. Голосом можно то же самое: «Джарвис, что пришло?»")))
        return frame

    def _appearance_card(self) -> QFrame:
        frame, lay = card(tr("Оформление"))
        lay.addWidget(muted(tr("Акцентный цвет (общий для всех страниц)")))
        swatches = QHBoxLayout()
        self.swatch_group = QButtonGroup(self)
        self.swatch_group.setExclusive(True)
        for name, color in ((tr(n), c) for n, c in ACCENTS.items()):
            b = QPushButton()
            b.setObjectName("Swatch")
            b.setCheckable(True)
            b.setToolTip(name)
            b.setStyleSheet(f"background: {color}; border-color: {color};")
            b.setChecked(color == self.ui.accent)
            b.clicked.connect(lambda _=False, c=color: self.ui.set_accent(c))
            self.swatch_group.addButton(b)
            swatches.addWidget(b)
        swatches.addStretch(1)
        lay.addLayout(swatches)
        lay.addWidget(muted(tr("Сцена главной страницы")))
        self.visual = QComboBox()
        for key, label in ((k, tr(v)) for k, v in VISUAL_MODES.items()):
            self.visual.addItem(label, key)
        self.visual.setCurrentIndex(max(0, self.visual.findData(self.ui.visual)))
        self.visual.currentIndexChanged.connect(lambda _i: self.ui.set_visual(str(self.visual.currentData())))
        lay.addWidget(self.visual)
        lay.addStretch(1)
        settings = QPushButton(tr("Все настройки…"))
        settings.clicked.connect(lambda: self.navigate.emit("Настройки"))
        lay.addWidget(settings)
        return frame

    def _sections_card(self) -> QFrame:
        frame, lay = card(tr("Разделы"))
        row = QHBoxLayout()
        for label, section in SECTION_LINKS:
            b = QPushButton(tr(label))
            b.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            b.clicked.connect(lambda _=False, s=section: self.navigate.emit(s))
            row.addWidget(b)
        lay.addLayout(row)
        return frame

    # --- behaviour -----------------------------------------------------------

    def showEvent(self, event: Any) -> None:  # noqa: N802
        self.refresh()
        self.timer.start()
        if not self._voices_loaded:
            self.load_voices()
        super().showEvent(event)

    def hideEvent(self, event: Any) -> None:  # noqa: N802
        self.timer.stop()
        super().hideEvent(event)

    def _apply_visual(self, mode: str) -> None:
        self.scene.setVisible(mode == "sphere")

    def set_activity(self, state: str) -> None:
        self.scene.set_state(state)
        self.state_label.setText(tr(STATE_TEXT.get(state, STATE_TEXT["idle"])))

    def set_wake(self, on: bool) -> None:
        self.wake.blockSignals(True)
        self.wake.setChecked(on)
        self.wake.blockSignals(False)

    def refresh(self) -> None:
        self.hello.setText(f"{greeting()}!")
        self.agenda.setText(agenda_text(self.app))
        last = self.app.session.last_provider
        self.model_now.setText(last or tr("ещё не отвечала"))
        ready = self.app.model_options()
        total = len(self.app.providers.chain)
        self.chain_info.setText(tr("Готово моделей: {0} из {1}. При лимите — автоматически следующая.",
                                   len(ready), total))
        if self.models.count() != len(ready) + 1:
            self.models.reload()
        self._refresh_quotas()

    def _refresh_quotas(self) -> None:
        while self.quota_box.count():
            item = self.quota_box.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
        for q in quota_rows(self.app):
            row = QWidget()
            row.setObjectName("Plain")
            rl = QVBoxLayout(row)
            rl.setContentsMargins(0, 0, 0, 0)
            rl.setSpacing(2)
            if not q["keys"]:
                text = tr("<b>{0}</b> — нет ключей", q['provider'].upper())
            else:
                parts = [tr("ключей {0}/{1} в работе", q['ok'], q['keys'])]
                if q["cooling"]:
                    parts.append(tr("на паузе {0}", q['cooling']))
                if q["bad"]:
                    parts.append(tr("<span style='color:#f85149'>исчерпано/неверно {0}</span>", q['bad']))
                if q["requests"] is not None:
                    parts.append(tr("осталось запросов {0}", q['requests']))
                if q["tokens"] is not None:
                    parts.append(tr("токенов {0}", q['tokens']))
                text = f"<b>{q['provider'].upper()}</b> — " + ", ".join(parts)
            label = QLabel(text)
            label.setWordWrap(True)
            rl.addWidget(label)
            if q["keys"]:
                bar = QProgressBar()
                bar.setRange(0, q["keys"])
                bar.setValue(q["ok"])
                bar.setTextVisible(False)
                bar.setFixedHeight(6)
                rl.addWidget(bar)
            self.quota_box.addWidget(row)
        today = replies_today(self.app)
        if today:
            top = ", ".join(f"{m.split(':', 1)[-1]} — {n}" for m, n in list(today.items())[:3])
            self.today.setText(tr("Ответов сегодня: {0} ({1})", sum(today.values()), top))
        else:
            self.today.setText(tr("Сегодня ответов ещё не было."))

    # --- language and voice ----------------------------------------------------

    def _lang_changed(self, _index: int) -> None:
        before = self.app.lang
        self.app.set_language(str(self.lang.currentData()))
        window = self.window()
        if self.app.lang != before and hasattr(window, "language_changed"):
            window.language_changed()
        self._voices_loaded = False
        self.load_voices()

    def _fill_voices(self, voices: list[dict[str, str]]) -> None:
        current = self.app.voice_for()
        self.voice.blockSignals(True)
        self.voice.clear()
        names = {v["id"]: v["name"] for v in voices}
        if current and current not in names:
            self.voice.addItem(tr("Текущий голос"), current)
        for v in voices:
            self.voice.addItem(v["name"], v["id"])
        if not current and not voices:
            self.voice.addItem(tr("Голос по умолчанию"), "")
        self.voice.setCurrentIndex(max(0, self.voice.findData(current)))
        self.voice.blockSignals(False)

    def load_voices(self) -> None:
        """Cartesia voices for the reply language (one light request, in the background)."""
        lang = self.app.lang
        if not self.app.providers.pools.get("cartesia") or not self.app.providers.pool("cartesia").has_keys:
            self.voice_info.setText(tr("Нет ключа Cartesia: озвучка локальная."))
            self._voices_loaded = True
            return
        self._voices_loaded = True

        def _work() -> list[dict[str, str]]:
            primary = getattr(self.app.voice_channel().tts, "primary", None)
            getter = getattr(primary, "get_voices", None)
            return getter(lang) if getter else []

        def _done(voices: list[dict[str, str]]) -> None:
            self._fill_voices(sorted(voices, key=lambda v: v.get("name", "")))
            self.voice_info.setText(tr("Голосов для языка: {0}", len(voices)) if voices else tr("Список голосов не получен."))

        def _fail(err: str) -> None:
            self._voices_loaded = False
            self.voice_info.setText(tr("Голоса не загрузились: {0}", err)[:160])

        run_bg(_work, _done, _fail)

    def _voice_changed(self, _index: int) -> None:
        voice_id = str(self.voice.currentData() or "")
        if voice_id:
            self.app.set_voice(voice_id, self.app.lang)
            self.voice_info.setText(tr("Голос: {0} (со следующей фразы)", self.voice.currentText()))
