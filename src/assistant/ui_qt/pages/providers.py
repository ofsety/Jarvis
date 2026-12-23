"""AI Providers page: LLM chain, key status (masked), STT/TTS, errors.

Never shows key values: only label (``GROQ #2``), an 8-char fingerprint
and status from :meth:`KeyPool.snapshot`.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QGroupBox, QHBoxLayout, QLabel, QPushButton, QSplitter, QVBoxLayout, QWidget
from PySide6.QtCore import Qt

from assistant.i18n import tr
from assistant.ui_qt.bridge import run_bg
from assistant.ui_qt.widgets import fill_table, make_table, muted, short_time, title

if TYPE_CHECKING:  # pragma: no cover
    from assistant.app import App


class ProvidersPage(QWidget):
    def __init__(self, app: App) -> None:
        super().__init__()
        self.app = app
        self.probe_results: dict[str, str] = {}

        self.active = QLabel()
        self.active.setObjectName("Badge")
        self.policy = muted(tr("Платные модели и endpoints запрещены политикой (policy.allow_paid = false); "
                               "OpenRouter — только модели «:free». Ключи: ~/.config/jarvis/secrets.env."))

        self.chain = make_table(["#", tr("Модель"), tr("Статус"), tr("Детали"), "Tools", tr("Бюджет входа"), tr("Доступна"),
                                 tr("Проверка")], stretch=3)
        self.keys = make_table([tr("Провайдер"), tr("Ключ"), tr("Отпечаток"), tr("Статус"), tr("Cooldown, с"), tr("Успехов"),
                                tr("Ошибок"), tr("Остаток запросов"), tr("Остаток токенов"), tr("Последняя ошибка")], stretch=9)
        self.voice = make_table([tr("Канал"), tr("Порядок"), tr("Провайдер"), tr("Доступен"), tr("Последняя ошибка")], stretch=4)
        self.errors = make_table([tr("Время"), tr("Событие"), tr("Сообщение")], stretch=2)

        refresh = QPushButton(tr("Обновить"))
        refresh.clicked.connect(self.refresh)
        self.probe_btn = QPushButton(tr("Проверить модели"))
        self.probe_btn.setObjectName("Primary")
        self.probe_btn.setToolTip(tr("Лёгкий запрос списка моделей у каждого провайдера (в фоне)"))
        self.probe_btn.clicked.connect(self.probe)
        reset = QPushButton(tr("Сбросить cooldown"))
        reset.setToolTip(tr("Снова пробовать ключи на паузе (неверные ключи остаются отключены)"))
        reset.clicked.connect(self._reset)

        top = QHBoxLayout()
        top.addWidget(title(tr("AI-провайдеры")))
        top.addStretch(1)
        top.addWidget(QLabel(tr("Активная модель:")))
        top.addWidget(self.active)
        buttons = QHBoxLayout()
        buttons.addWidget(refresh)
        buttons.addWidget(self.probe_btn)
        buttons.addWidget(reset)
        buttons.addStretch(1)

        def group(name: str, widget: QWidget) -> QGroupBox:
            box = QGroupBox(name)
            lay = QVBoxLayout(box)
            lay.addWidget(widget)
            return box

        split = QSplitter(Qt.Orientation.Vertical)
        split.addWidget(group(tr("Цепочка LLM (порядок переключения)"), self.chain))
        split.addWidget(group(tr("API-ключи"), self.keys))
        split.addWidget(group(tr("Голос: STT / TTS"), self.voice))
        split.addWidget(group(tr("Последние ошибки API и статусы ключей"), self.errors))
        for i, stretch in enumerate((4, 3, 2, 2)):
            split.setStretchFactor(i, stretch)

        layout = QVBoxLayout(self)
        layout.addLayout(top)
        layout.addWidget(self.policy)
        layout.addLayout(buttons)
        layout.addWidget(split, 1)

        self.timer = QTimer(self)
        self.timer.setInterval(3000)
        self.timer.timeout.connect(self.refresh)
        self.refresh()

    def showEvent(self, event: Any) -> None:  # noqa: N802
        self.refresh()
        self.timer.start()
        super().showEvent(event)

    def hideEvent(self, event: Any) -> None:  # noqa: N802
        self.timer.stop()
        super().hideEvent(event)

    # --- data ----------------------------------------------------------------

    def refresh(self) -> None:
        ps = self.app.providers
        self.active.setText(self.app.session.last_provider or tr("ещё не использовалась"))
        rows = []
        for i, entry in enumerate(ps.chain, 1):
            p = entry.provider
            caps = getattr(p, "capabilities", None)
            available = ""
            if p is not None:
                try:
                    # Cheap: key pool state / cached probe, no network for cloud models.
                    available = tr("да") if p.is_available() else tr("нет")
                except Exception:
                    available = tr("нет")
                last = getattr(p, "last_error", "")
                detail = last or entry.detail
            else:
                detail = entry.detail
            rows.append([i, entry.ref, entry.status, detail,
                         tr("да") if caps is not None and caps.supports_tools else ("" if caps is None else tr("нет")),
                         getattr(caps, "input_budget", "") if caps is not None else "",
                         available, self.probe_results.get(entry.ref, "")])
        fill_table(self.chain, rows, status_col=2)

        key_rows = []
        for name, pool in ps.pools.items():
            snap = pool.snapshot()
            if not snap:
                key_rows.append([name.upper(), tr("нет ключей"), "", "no_keys", "", "", "", "", "", ""])
            for k in snap:
                key_rows.append([name.upper(), k["label"], k["fingerprint"], k["status"], k["cooldown_s"] or "",
                                 k["successes"], k["failures"],
                                 "" if k["remaining_requests"] is None else k["remaining_requests"],
                                 "" if k["remaining_tokens"] is None else k["remaining_tokens"],
                                 k["last_error"]])
        fill_table(self.keys, key_rows, status_col=3)
        self._refresh_voice()

        events = self.app.events.history(limit=40, kinds=("api_error", "key_status", "stt_fallback",
                                                          "tts_fallback", "provider_switch"))
        fill_table(self.errors, [[short_time(e.created_at), e.title, e.message] for e in events])

    def _refresh_voice(self) -> None:
        cfg = self.app.config
        rows: list[list[Any]] = []
        channel = self.app._voice
        for kind, order in (("STT", cfg.stt.get("order", [])), ("TTS", cfg.tts.get("order", []))):
            router = None
            if channel is not None:
                router = channel.stt if kind == "STT" else channel.tts
            built = {getattr(p, "name", ""): p for p in getattr(router, "providers", [])}
            for i, name in enumerate(order, 1):
                p = built.get(name)
                if p is None and channel is None:
                    pool = self.app.providers.pools.get(name)
                    if pool is not None:
                        ok = tr("да") if pool.has_usable_key() else tr("нет ключей")
                    else:
                        ok = tr("локально") if name == "pyttsx3" else ""
                    rows.append([kind, i, name, ok, ""])
                    continue
                if p is None:
                    rows.append([kind, i, name, tr("не настроен"), ""])
                    continue
                try:
                    ok = tr("да") if p.is_available() else tr("нет")
                except Exception:
                    ok = tr("нет")
                errs = getattr(router, "last_errors", {}) or {}
                rows.append([kind, i, name, ok, errs.get(name, getattr(p, "last_error", ""))])
        fill_table(self.voice, rows)

    def probe(self) -> None:
        self.probe_btn.setEnabled(False)
        self.probe_btn.setText(tr("Проверяю…"))
        entries = [(e.ref, e.provider) for e in self.app.providers.chain if e.provider is not None]

        def _work() -> dict[str, str]:
            out: dict[str, str] = {}
            for ref, provider in entries:
                fn = getattr(provider, "probe", None)
                if fn is None:
                    out[ref] = tr("нет проверки")
                    continue
                try:
                    ok, detail = fn()
                    out[ref] = ("OK " if ok else tr("НЕТ ")) + str(detail)[:120]
                except Exception as exc:
                    out[ref] = tr("ошибка: {0}", type(exc).__name__)
            return out

        def _done(result: dict[str, str]) -> None:
            self.probe_results.update(result)
            self.probe_btn.setEnabled(True)
            self.probe_btn.setText(tr("Проверить модели"))
            self.refresh()

        def _fail(err: str) -> None:
            self.probe_btn.setEnabled(True)
            self.probe_btn.setText(tr("Проверить модели"))

        run_bg(_work, _done, _fail)

    def _reset(self) -> None:
        for pool in self.app.providers.pools.values():
            pool.reset()
        for entry in self.app.providers.chain:
            if entry.provider is not None and hasattr(entry.provider, "model_missing"):
                entry.provider.model_missing = False
        self.app.events.publish("info", tr("Cooldown ключей сброшен вручную"))
        self.refresh()
