"""Voice page: «Джарвис» / "Hey Jarvis" hands-free mode, hotkey activation, push-to-talk, STT/TTS checks.

Recording runs in a child process (PortAudio can segfault on some
Windows drivers); playback uses winsound from a worker thread.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QTimer, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from assistant.ui_qt.bridge import run_bg
from assistant.config.providers import save_user_overrides
from assistant.i18n import tr
from assistant.ui_qt.widgets import muted, title
from assistant.voice.hands_free import STATE_TEXT

if TYPE_CHECKING:  # pragma: no cover
    from assistant.app import App

STATES = {
    "idle": ("Ожидание", "#8b949e"),
    "recording": ("● Запись — говорите", "#f85149"),
    "transcribing": ("Распознаю…", "#d29922"),
    "thinking": ("Думаю…", "#4c8dff"),
    "speaking": ("Говорю… (Стоп — прервать)", "#3fb950"),
    "error": ("Ошибка", "#f85149"),
}


class VoicePage(QWidget):
    #: Text recognised and sent to the assistant.
    sent = Signal(str)
    #: The assistant answered a voice request (chat page re-renders).
    answered = Signal()
    # hands-free loop callbacks (worker threads) -> GUI thread
    _hf_state = Signal(str, str)
    _hf_level = Signal(int)
    _hf_exchange = Signal(str, str)
    #: The text of the phrase being said (voice/hands_free.py, on_draft).
    draft = Signal(object)
    #: Hands-free state for the tray icon ("armed", "recording", "speaking" ...).
    listening_state = Signal(str)
    #: Something shown on the voice page changed (the web page re-reads it).
    updated = Signal()

    def __init__(self, app: App) -> None:
        super().__init__()
        self.app = app
        self._stop_event: Any = None
        self._asked = 0  # number of the last request; «Стоп» makes older ones silent
        self.state = "idle"
        self.hf: Any = None
        self.wake_on = False  # the user's «Джарвис» toggle
        self._starting = False
        self._pending_activate: str | None = None
        self._hf_state.connect(self._on_hf_state)
        self._hf_level.connect(self._on_hf_level)
        self._hf_exchange.connect(self._on_hf_exchange)

        # --- hands-free ("Hey Jarvis") ---------------------------------------
        voice_cfg = app.config.voice
        self.hf_btn = QPushButton(tr("Включить «Джарвис»"))
        self.hf_btn.setObjectName("Primary")
        self.hf_btn.setMinimumHeight(44)
        self.hf_btn.clicked.connect(self.toggle_hands_free)
        self.hf_state_label = QLabel(tr(STATE_TEXT["off"]))
        self.hf_state_label.setObjectName("Badge")
        self.level = QProgressBar()
        self.level.setRange(0, 3000)
        self.level.setTextVisible(False)
        self.level.setFixedHeight(10)
        self.level.setToolTip(tr("Уровень сигнала микрофона"))
        self.continuation = QSpinBox()
        self.continuation.setRange(0, 30)
        self.continuation.setValue(int(voice_cfg.get("continuation_s", 4)))
        self.continuation.setSuffix(tr(" с продолжение"))
        self.continuation.setToolTip(tr("Сколько слушать уточнение после ответа без повторного «Джарвис»"))
        self.continuation.valueChanged.connect(self._continuation_changed)
        self.threshold = QDoubleSpinBox()
        self.threshold.setRange(0.2, 0.95)
        self.threshold.setSingleStep(0.05)
        self.threshold.setValue(float(voice_cfg.get("wake_threshold", 0.5)))
        self.threshold.setPrefix(tr("порог "))
        self.autostart = QCheckBox(tr("Включать при запуске"))
        self.autostart.setChecked(bool(voice_cfg.get("autostart", False)))
        self.autostart.toggled.connect(lambda on: save_user_overrides({"voice": {"autostart": bool(on)}}))
        self.live_text = QCheckBox(tr("Показывать текст, пока я говорю"))
        self.live_text.setChecked(bool(voice_cfg.get("live_text", True)))
        self.live_text.toggled.connect(self._live_text_changed)
        self.barge = QComboBox()
        self.barge.addItem(tr("Перебивать голосом — динамики (эхоподавление)"), "auto")
        self.barge.addItem(tr("Перебивать голосом — наушники"), "headphones")
        self.barge.addItem(tr("Перебивать только словом «Джарвис» / Win+Alt"), "wake")
        self.barge.setCurrentIndex(max(0, self.barge.findData(str(voice_cfg.get("barge_in", "auto")))))
        self.barge.setToolTip(tr("Начните говорить, пока Jarvis отвечает, — он замолчит и выслушает. "
                                 "Применится при следующем включении голосовой активации."))
        self.barge.currentIndexChanged.connect(self._barge_changed)
        self.hf_log = muted("")
        phrases = ", ".join(f"«{p.capitalize()}»" for p in app.wake_phrases())
        hf_box = QGroupBox(tr("Голосовая активация — скажите {0} или «Hey Jarvis» и вопрос; Win+Alt — "
                              "без слова",
                              phrases))
        hv = QVBoxLayout(hf_box)
        hr = QHBoxLayout()
        hr.addWidget(self.hf_btn)
        hr.addWidget(self.hf_state_label, 1)
        hv.addLayout(hr)
        hv.addWidget(self.level)
        ho = QHBoxLayout()
        ho.addWidget(self.continuation)
        ho.addWidget(self.threshold)
        ho.addWidget(self.autostart)
        ho.addWidget(self.live_text)
        ho.addStretch(1)
        hv.addLayout(ho)
        hv.addWidget(self.barge)
        hv.addWidget(muted(tr("Слово пробуждения и конец фразы определяются локально (Vosk для «Джарвис», "
                              "openWakeWord для «Hey Jarvis», Silero VAD); в облако уходит только сама фраза. "
                              "Пока Jarvis отвечает, можно просто начать говорить — он замолчит и выслушает "
                              "(его собственный голос вычитается из микрофона локально). "
                              "«Стоп» / «отмена» останавливают задачу. "
                              "Подтверждение действий в голосовом разговоре можно дать голосом: «да» / «нет».")))
        hv.addWidget(self.hf_log)

        self.state_label = QLabel()
        self.state_label.setObjectName("Badge")
        self.ptt = QPushButton(tr("Удерживайте, чтобы говорить"))
        self.ptt.setObjectName("Primary")
        self.ptt.setMinimumHeight(56)
        self.ptt.pressed.connect(self.start_recording)
        self.ptt.released.connect(self.stop_recording)
        QShortcut(QKeySequence("F9"), self, activated=self._toggle)
        self.max_len = QSpinBox()
        self.max_len.setRange(3, 60)
        self.max_len.setValue(20)
        self.max_len.setSuffix(tr(" с макс."))
        self.to_agent = QCheckBox(tr("Отправлять распознанное ассистенту"))
        self.to_agent.setChecked(True)
        self.speak_reply = QCheckBox(tr("Озвучивать ответ"))
        self.speak_reply.setChecked(True)
        self.lang = QComboBox()
        for code, label in (("auto", tr("Язык: авто")), ("ru", tr("Русский")), ("en", "English"), ("uk", tr("Українська")),
                            ("es", "Español")):
            self.lang.addItem(label, code)
        self.heard = muted("")
        self.stop_btn = QPushButton(tr("Стоп"))
        self.stop_btn.setObjectName("Danger")
        self.stop_btn.clicked.connect(self.stop_all)

        ptt_box = QGroupBox(tr("Голосовой ввод (push-to-talk, F9 — начать/закончить)"))
        pv = QVBoxLayout(ptt_box)
        row = QHBoxLayout()
        row.addWidget(self.ptt, 1)
        row.addWidget(self.stop_btn)
        pv.addLayout(row)
        opts = QHBoxLayout()
        opts.addWidget(self.lang)
        opts.addWidget(self.max_len)
        opts.addWidget(self.to_agent)
        opts.addWidget(self.speak_reply)
        opts.addStretch(1)
        pv.addLayout(opts)
        pv.addWidget(self.heard)

        # TTS check
        self.tts_text = QPlainTextEdit(tr("Привет! Я Jarvis. Проверка синтеза речи."))
        self.tts_text.setFixedHeight(70)
        speak = QPushButton(tr("Озвучить"))
        speak.clicked.connect(self.speak_text)
        self.voices = QComboBox()
        self.voices.addItem(tr("Голос по умолчанию для языка"), "")
        load_voices = QPushButton(tr("Загрузить голоса Cartesia"))
        load_voices.clicked.connect(self.load_voices)
        use_voice = QPushButton(tr("Сделать голосом Jarvis"))
        use_voice.setToolTip(tr("Сохранить выбранный голос для его языка"))
        use_voice.clicked.connect(self.use_voice)
        self._voice_lang: dict[str, str] = {}
        tts_box = QGroupBox(tr("Синтез речи (Cartesia → pyttsx3)"))
        tv = QVBoxLayout(tts_box)
        tv.addWidget(self.tts_text)
        line = QHBoxLayout()
        line.addWidget(self.voices, 1)
        line.addWidget(load_voices)
        line.addWidget(speak)
        line.addWidget(use_voice)
        tv.addLayout(line)

        # Microphones
        self.mics = QComboBox()
        self.mics.addItem(tr("Микрофон по умолчанию (Windows)"), None)
        list_mics = QPushButton(tr("Найти микрофоны"))
        list_mics.clicked.connect(self.load_mics)
        apply_mic = QPushButton(tr("Использовать"))
        apply_mic.clicked.connect(self.apply_mic)
        mic_box = QGroupBox(tr("Микрофон"))
        mr = QHBoxLayout(mic_box)
        mr.addWidget(self.mics, 1)
        mr.addWidget(list_mics)
        mr.addWidget(apply_mic)

        self.info = muted("")
        head = QHBoxLayout()
        head.addWidget(title(tr("Голос")))
        head.addStretch(1)
        head.addWidget(self.state_label)
        layout = QVBoxLayout(self)
        layout.addLayout(head)
        layout.addWidget(muted(tr("Распознавание: Groq Whisper → Cartesia Ink (облако, ключи из secrets.env). "
                                  "Запись идёт только пока кнопка нажата.")))
        layout.addWidget(hf_box)
        layout.addWidget(ptt_box)
        layout.addWidget(tts_box)
        layout.addWidget(mic_box)
        layout.addWidget(self.info)
        layout.addStretch(1)
        self.set_state("idle")
        if self.autostart.isChecked():
            QTimer.singleShot(1500, self.start_hands_free)

    # --- hands-free ------------------------------------------------------------

    def toggle_hands_free(self) -> None:
        if self.wake_on:
            self.stop_hands_free()
        else:
            self.start_hands_free()

    def start_hands_free(self) -> None:
        """Turn the wake word on (starts the microphone loop if needed)."""
        self.wake_on = True
        self.hf_btn.setText(tr("Выключить «Джарвис»"))
        if self.hf is not None and self.hf.running:
            self.hf.set_wake_enabled(True)
            return
        self._start_loop(wake=True)

    def activate_listening(self, source: str = "hotkey") -> None:
        """Listen now without the wake word (Win+Alt). Starts the loop if needed."""
        if self.hf is not None and self.hf.running:
            self.hf.activate(source)
            return
        self._pending_activate = source
        self._start_loop(wake=self.wake_on)

    def _start_loop(self, wake: bool) -> None:
        if self._starting:
            return
        self._starting = True
        self.hf_btn.setEnabled(False)
        self.hf_state_label.setText(tr("Подготовка моделей…"))

        def _prepare() -> Any:
            from assistant.voice.wakeword import ensure_models

            self.app.config.raw.setdefault("voice", {})["wake_threshold"] = round(self.threshold.value(), 2)
            ensure_models(str(self.app.config.voice.get("wake_word", "hey_jarvis")), self.app.wake_config())
            return self.app.hands_free(
                wake_enabled=wake,
                on_state=lambda st, d: self._hf_state.emit(st, d),
                on_level=lambda v: self._hf_level.emit(v),
                on_exchange=lambda r, t: self._hf_exchange.emit(r, t),
                on_draft=self.draft.emit,
            )

        def _ready(loop: Any) -> None:
            self._starting = False
            self.hf = loop
            loop.continuation_s = float(self.continuation.value())
            loop.start()
            pending, self._pending_activate = self._pending_activate, None
            if pending:
                loop.activate(pending)
            self.hf_btn.setEnabled(True)

        def _fail(err: str) -> None:
            self._starting = False
            self._pending_activate = None
            self.hf_btn.setEnabled(True)
            self._on_hf_state("error", err)

        run_bg(_prepare, _ready, _fail)

    def stop_hands_free(self) -> None:
        """Wake word off and the microphone closed (Win+Alt starts it again)."""
        self.wake_on = False
        loop, self.hf = self.hf, None
        if loop is not None:
            run_bg(loop.stop)
        self.hf_btn.setText(tr("Включить «Джарвис»"))
        self._on_hf_state("off", "")
        self.level.setValue(0)

    def language_changed(self) -> None:
        """Another language has another wake word model: start the microphone loop again with it."""
        if self.hf is None:
            return
        wake = self.wake_on
        self.stop_hands_free()
        if wake:
            self.start_hands_free()

    def shutdown(self) -> None:
        if self.hf is not None:
            try:
                self.hf.stop()
            except Exception:
                pass
            self.hf = None

    def _live_text_changed(self, on: bool) -> None:
        self.app.config.raw.setdefault("voice", {})["live_text"] = bool(on)
        save_user_overrides({"voice": {"live_text": bool(on)}})
        if self.hf is not None:
            self.hf.set_live_text(bool(on))

    def _barge_changed(self, _index: int) -> None:
        mode = str(self.barge.currentData())
        self.app.config.raw.setdefault("voice", {})["barge_in"] = mode
        save_user_overrides({"voice": {"barge_in": mode}})
        if self.hf is not None:
            self.hf_log.setText(tr("Режим перебивания применится после перезапуска голосовой активации."))

    def _continuation_changed(self, value: int) -> None:
        if self.hf is not None:
            self.hf.continuation_s = float(value)
        save_user_overrides({"voice": {"continuation_s": int(value)}})

    def _on_hf_state(self, state: str, detail: str) -> None:
        text = tr(STATE_TEXT.get(state, state))
        self.hf_state_label.setText(text + (f": {detail}" if detail else ""))
        colors = {"error": "#f85149", "recording": "#f85149", "continuation": "#f85149",
                  "speaking": "#3fb950", "thinking": "#4c8dff", "armed": "#d29922"}
        self.hf_state_label.setStyleSheet(f"color: {colors.get(state, '#8b949e')};")
        if state in ("off", "error") and self.hf is not None and not self.hf.running:
            self.hf = None
            self.wake_on = False
            self.hf_btn.setText(tr("Включить «Джарвис»"))
        self.listening_state.emit(state)

    def _on_hf_level(self, value: int) -> None:
        self.level.setValue(min(3000, value))

    def _on_hf_exchange(self, role: str, text: str) -> None:
        who = tr("Вы") if role == "user" else "Jarvis"
        lines = (self.hf_log.text().splitlines() + [f"{who}: {text[:300]}"])[-6:]
        self.hf_log.setText("\n".join(lines))
        self.updated.emit()
        if role == "assistant":
            self.answered.emit()

    # --- state ---------------------------------------------------------------

    def set_state(self, state: str, detail: str = "") -> None:
        self.state = state
        text, color = STATES.get(state, (state, "#8b949e"))
        text = tr(text)
        self.state_label.setText(text + (f": {detail}" if detail else ""))
        self.state_label.setStyleSheet(f"color: {color};")
        self.ptt.setEnabled(state in ("idle", "error", "recording"))
        if self.hf is None:  # push-to-talk without the hands-free loop: same indicators
            self.listening_state.emit("off" if state == "idle" else state)
        self.updated.emit()

    def _channel(self) -> Any:
        return self.app.voice_channel()

    # --- push-to-talk ----------------------------------------------------------

    def _toggle(self) -> None:
        if self.state == "recording":
            self.stop_recording()
        elif self.state in ("idle", "error"):
            self.start_recording()

    def start_recording(self) -> None:
        if self.hf is not None and self.hf.running:
            # One microphone stream: the hands-free listener captures the phrase
            # and its VAD ends it; the answer comes through the same loop.
            self.hf.listener.listen_now(float(self.max_len.value()), "ptt")
            return
        if self.state not in ("idle", "error"):
            return
        from assistant.voice.audio import new_stop_event

        try:
            channel = self._channel()
        except Exception as exc:
            self.set_state("error", str(exc)[:120])
            return
        channel.stop_speaking()  # barge-in: talking interrupts playback
        self._stop_event = new_stop_event()
        stop = self._stop_event
        language = self.lang.currentData()
        self.set_state("recording")
        seconds = float(self.max_len.value())

        def _work() -> Any:
            return channel.listen(duration=seconds, isolated=True, stop_event=stop,
                                  language=None if language == "auto" else language)

        def _done(result: Any) -> None:
            self._stop_event = None
            if not result.text:
                self.set_state("error", result.error or tr("речь не распознана"))
                return
            used = getattr(channel.stt, "last_used", "")
            self.heard.setText(tr("Распознано ({0}): {1}", used, result.text))
            if self.to_agent.isChecked():
                self.ask_agent(result.text)
            else:
                self.set_state("idle")

        run_bg(_work, _done, lambda err: self.set_state("error", err[:120]))

    def stop_recording(self) -> None:
        if self._stop_event is not None and self.state == "recording":
            self._stop_event.set()
            self.set_state("transcribing")

    def ask_agent(self, text: str) -> None:
        self.set_state("thinking")
        self.sent.emit(text)
        self._asked += 1
        asked = self._asked

        def _done(result: Any) -> None:
            self.answered.emit()
            if asked != self._asked:
                return  # «Стоп» was pressed
            reply = getattr(result, "response", "")
            self.heard.setText(self.heard.text() + f"\nJarvis: {reply[:400]}")
            if reply and self.speak_reply.isChecked():
                self._speak(reply)
            else:
                self.set_state("idle")

        run_bg(lambda: self.app.agent.process_message(text), _done,
               lambda err: self.set_state("error", err[:120]))

    # --- TTS -------------------------------------------------------------------

    def speak_text(self) -> None:
        text = self.tts_text.toPlainText().strip()
        if text:
            voice = self.voices.currentData() or None
            self._speak(text, voice)

    def _speak(self, text: str, voice: str | None = None) -> None:
        try:
            channel = self._channel()
        except Exception as exc:
            self.set_state("error", str(exc)[:120])
            return
        self.set_state("speaking")
        kwargs = {"voice_id": voice} if voice else {}

        def _done(result: Any) -> None:
            if getattr(result, "success", False):
                used = getattr(channel.tts, "last_used", "")
                self.info.setText(tr("Озвучено: {0}, {1} с", used, f"{getattr(result, 'duration', 0):.1f}"))
                self.set_state("idle")
            else:
                self.set_state("error", getattr(result, "error", "")[:120])

        run_bg(lambda: channel.speak(text, block=True, **kwargs), _done,
               lambda err: self.set_state("error", err[:120]))

    def stop_all(self) -> None:
        if self._stop_event is not None:
            self._stop_event.set()
        self._asked += 1
        self.app.agent.cancel()
        if self.hf is not None and self.hf.running:
            self.hf.stop_turn()
        elif self.app._voice is not None:
            self.app._voice.stop_speaking()
        self.set_state("idle")

    def load_voices(self) -> None:
        lang = self.lang.currentData()
        lang = "" if lang == "auto" else lang

        def _work() -> list[dict[str, str]]:
            return self._channel().tts.get_voices(lang)

        def _done(voices: list[dict[str, str]]) -> None:
            self.voices.clear()
            self.voices.addItem(tr("Голос по умолчанию для языка"), "")
            current = {self.app.voice_for(code) for code in ("ru", "en", "uk", "es")}
            for v in voices:
                mark = tr(" — сейчас") if v["id"] in current else ""
                self.voices.addItem(f"{v['name']} ({v['language']}){mark}", v["id"])
                self._voice_lang[v["id"]] = v.get("language", "") or "ru"
            self.info.setText(tr("Голосов: {0}", len(voices)) if voices else tr("Голоса не получены (нет ключа Cartesia?)"))

        run_bg(_work, _done, lambda err: self.info.setText(err))

    def use_voice(self) -> None:
        """Save the selected Cartesia voice as Jarvis' voice for its language."""
        voice_id = self.voices.currentData()
        if not voice_id:
            self.info.setText(tr("Сначала загрузите голоса и выберите один."))
            return
        lang = self._voice_lang.get(voice_id, "ru")
        self.app.set_voice(voice_id, lang)
        self.info.setText(tr("Голос для языка {0} сохранён: {1}", lang, self.voices.currentText()))

    # --- microphones -------------------------------------------------------

    def load_mics(self) -> None:
        from assistant.voice.audio import list_input_devices_isolated

        def _done(result: tuple[list[dict], str]) -> None:
            devices, error = result
            self.mics.clear()
            self.mics.addItem(tr("Микрофон по умолчанию (Windows)"), None)
            for d in devices:
                self.mics.addItem(f"[{d['index']}] {d['name']}", d["index"])
            self.info.setText(error or tr("Найдено микрофонов: {0}", len(devices)))

        run_bg(list_input_devices_isolated, _done, lambda err: self.info.setText(err))

    def apply_mic(self) -> None:
        from assistant.voice.config import AudioConfig

        index = self.mics.currentData()
        self.app._voice = None
        self.app.voice_channel(AudioConfig(input_device=index) if index is not None else None)
        self.info.setText(tr("Микрофон: {0}", self.mics.currentText()))

