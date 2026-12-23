"""Hands-free voice loop: wake word -> phrase -> STT -> agent -> TTS -> follow-up.

* After an answer the microphone stays open for ``continuation_s`` seconds
  without the wake word, so a follow-up question needs no "Hey Jarvis".
* Barge-in: the wake word during playback stops the playback at once and
  starts listening.
* Stop phrases ("стоп", "отмена", "stop" ...) cancel the running request
  and playback instead of being sent to the model.
* :meth:`HandsFreeLoop.activate` starts listening without the wake word
  (global hotkey Win+Alt); with ``wake_enabled=False`` the loop serves only
  such activations and the continuation window.
* Voice confirmation: while a turn runs, a tool that needs confirmation is
  asked aloud ("Отправить Андрею …? Да или нет?") and the answer is heard
  through the same microphone (:meth:`HandsFreeLoop.confirm`).
"""
from __future__ import annotations

import logging
import queue
import re
import threading
from typing import Any, Callable

from assistant.i18n import tr
from assistant.voice.config import AudioConfig
from assistant.voice.cues import play_cue
from assistant.voice.wakeword import strip_wake_words
from assistant.voice.wav import pcm_to_wav

logger = logging.getLogger(__name__)

#: One of these words in a phrase of up to three stops Jarvis.
STOP_PHRASES = {
    "стоп", "хватит", "отмена", "отмени", "замолчи", "тихо", "остановись", "прекрати",
    "stop", "cancel", "enough", "be quiet", "shut up",
    "detente", "basta", "callate", "silencio",
}
#: These mean something else in a longer phrase («para mañana», «más alto», «cancela la alarma»).
STOP_ALONE = {"para", "para ya", "parate", "alto", "cancela", "cancelar", "ya basta", "dejalo"}

STATE_TEXT = {
    "off": "Выключено",
    "starting": "Запуск микрофона…",
    "armed": "Жду «Джарвис»",
    "hotkey_only": "Жду Win+Alt",
    "recording": "● Слушаю",
    "continuation": "● Слушаю продолжение",
    "transcribing": "Распознаю…",
    "thinking": "Думаю…",
    "speaking": "Говорю (скажите «Джарвис», чтобы перебить)",
    "confirming": "Жду «да» или «нет»",
    "error": "Ошибка",
}


YES_WORDS = {"да", "давай", "подтверждаю", "конечно", "ага", "угу", "отправляй", "отправь", "выполняй",
             "делай", "можно", "разрешаю", "согласен", "согласна", "верно", "точно", "yes", "yeah", "ok", "okay",
             "окей", "ок", "sure", "go", "si", "claro", "vale", "adelante", "dale", "confirmo", "envialo", "envia",
             "hazlo", "correcto", "exacto", "supuesto"}
NO_WORDS = {"нет", "не", "отмена", "отмени", "стоп", "отказ", "запрещаю", "нельзя", "no", "nope",
            "cancel", "stop", "cancela", "espera", "detente", "nada", "tampoco", "nunca"}


def _plain(text: str) -> list[str]:
    """Words in lower case; Spanish accents are dropped, Cyrillic «й» is kept."""
    low = (text or "").lower().replace("ё", "е").translate(str.maketrans("áéíóúü", "aeiouu"))
    return re.sub(r"[^\w\s]", " ", low).split()


def parse_yes_no(text: str) -> bool | None:
    """«Да, отправляй» -> True, «нет, не надо» -> False, anything else -> None."""
    words = _plain(text)
    if not words:
        return None
    if words[:2] == ["да", "нет"]:  # «да нет, не надо» is a no
        return False
    if "no" in words[1:] and (words[0] != "si" or "pero" in words):
        return False  # «claro que no», «vale, pero no lo envíes»; «sí, no hay problema» is a yes
    for word in words[:4]:  # the first decisive word wins: «да, не вопрос» is a yes
        if word in NO_WORDS:
            return False
        if word in YES_WORDS:
            return True
    return None


def is_stop_phrase(text: str) -> bool:
    words = _plain(text)
    if words and words[-1] == "jarvis":  # «para, Jarvis»
        words = words[:-1]
    if not words or len(words) > 3:
        return False
    phrase = " ".join(words)
    return phrase in STOP_PHRASES or phrase in STOP_ALONE or any(w in STOP_PHRASES for w in words)


class HandsFreeLoop:
    def __init__(
        self,
        agent: Any,
        channel: Any,
        listener: Any,
        *,
        continuation_s: float = 8.0,
        language: str | None = None,
        on_state: Callable[[str, str], None] | None = None,
        on_exchange: Callable[[str, str], None] | None = None,
        on_level: Callable[[int], None] | None = None,
        cues: bool = True,
        wake_phrases: tuple[str, ...] = (),
    ) -> None:
        self.agent = agent
        self.channel = channel
        self.listener = listener
        self.listener.on_event = self._on_event
        self.continuation_s = continuation_s
        self.language = language
        self.on_state = on_state
        self.on_exchange = on_exchange
        self.on_level = on_level
        self.state = "off"
        self._busy = threading.Event()
        #: (audio, source, text already recognized or None)
        self._queue: queue.Queue[tuple[bytes, str, str | None] | None] = queue.Queue()
        self._turn = 0  # grows with every «Стоп»: an older turn must stay silent
        self._worker: threading.Thread | None = None
        self._running = False
        self._ready = threading.Event()
        self._pending_activation: str | None = None
        self._confirm_slot: queue.Queue[bytes] | None = None
        self._player: Any = None
        self._old_player: Any = None
        self.cues = cues
        self.wake_phrases = wake_phrases
        self.engines: list[str] = []

    # --- lifecycle -------------------------------------------------------

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._set("starting")
        if getattr(self.listener, "plays_audio", False) is True and hasattr(self.channel, "set_player"):
            # Answers go through the microphone process: it cancels their echo,
            # so the user can interrupt by simply talking (voice/echo.py).
            from assistant.voice.player import ListenerPlayer

            self._player = ListenerPlayer(self.listener)
            self._old_player = self.channel.set_player(self._player)
        self._worker = threading.Thread(target=self._work, daemon=True, name="hands-free")
        self._worker.start()
        self.listener.start()

    def stop(self) -> None:
        self._running = False
        self._ready.clear()
        self._queue.put(None)
        if self._confirm_slot is not None:
            self._confirm_slot.put(b"")
        try:
            if self._player is not None:
                self._player.stop()
                self.channel.set_player(self._old_player)
                self._player = None
            self.listener.stop()
        finally:
            self._set("off")

    def stop_turn(self) -> None:
        """«Стоп»: drop the current request at any stage (recognizing, thinking,
        speaking). The microphone and the wake word stay on."""
        self._turn += 1
        self.agent.cancel()
        self.channel.stop_speaking()
        while True:  # phrases that were waiting for their turn
            try:
                item = self._queue.get_nowait()
            except queue.Empty:
                break
            if item is None:  # the loop itself is being shut down
                self._queue.put(None)
                break
        if self._confirm_slot is not None:
            self._confirm_slot.put(b"")
        if self._running and self._ready.is_set():
            self._set(self._idle_state(), tr("остановлено"))

    @property
    def running(self) -> bool:
        return self._running

    @property
    def wake_enabled(self) -> bool:
        return bool(getattr(getattr(self.listener, "cfg", None), "wake_enabled", True))

    def set_wake_enabled(self, enabled: bool) -> None:
        setter = getattr(self.listener, "set_wake_enabled", None)
        if callable(setter):
            setter(enabled)
        if not self._busy.is_set() and self._ready.is_set():
            self._set(self._idle_state())

    def _idle_state(self) -> str:
        return "armed" if self.wake_enabled else "hotkey_only"

    def activate(self, source: str = "hotkey") -> None:
        """Listen now without the wake word (hotkey). Interrupts speech."""
        if not self._running:
            self.start()
        if self.channel.is_speaking:
            self.channel.stop_speaking()
        if not self._ready.is_set():
            self._pending_activation = source  # the microphone is still starting
            return
        self._listen(source)

    def _listen(self, source: str) -> None:
        if self.cues:
            play_cue("listen")
        # Nothing said for this long: Jarvis stops listening (back to the wake word).
        self.listener.listen_now(max(self.continuation_s, 3.0), source)
        self._set("recording", "")

    def in_turn(self) -> bool:
        """True on the worker thread while a voice request is being handled."""
        return self._worker is not None and threading.current_thread() is self._worker

    def confirm(self, question: str, timeout_s: float = 7.0) -> bool | None:
        """Ask aloud and hear «да»/«нет» (two tries). None = no clear answer."""
        if not self._running or not self.in_turn():
            return None
        for attempt in range(2):
            self._set("confirming", question[:120])
            self.channel.speak(question if attempt == 0 else tr("Не расслышал: да или нет?"), block=True)
            slot: queue.Queue[bytes] = queue.Queue()
            self._confirm_slot = slot
            try:
                if self.cues:
                    play_cue("listen")
                self.listener.listen_now(timeout_s, "confirm")
                try:
                    pcm = slot.get(timeout=timeout_s + 25)
                except queue.Empty:
                    pcm = b""
            finally:
                self._confirm_slot = None
            if not pcm or not self._running:
                return None
            try:
                answer = self.transcribe(pcm)
            except Exception as exc:
                logger.info("confirmation not recognized: %s", exc)
                continue
            self._exchange("user", answer)
            verdict = parse_yes_no(answer)
            if verdict is not None:
                self._set("thinking")
                return verdict
        return None

    def record(self, max_s: float = 180.0, end_silence_ms: int = 3000, start_timeout_s: float = 8.0,
               prompt: str = "") -> bytes | None:
        """Record a long phrase (a voice message): pauses up to ``end_silence_ms``.

        Works in a voice turn and from the text chat alike, as long as the
        listener runs (it owns the microphone). Returns 16 kHz PCM, b"" if
        nothing was said, None if the listener is not available.
        """
        if not self._running or not self._ready.is_set():
            return None
        if prompt and self.in_turn():
            self.channel.speak(prompt, block=True)
        slot: queue.Queue[bytes] = queue.Queue()
        self._confirm_slot = slot
        try:
            self._set("recording", tr("голосовое сообщение"))
            if self.cues:
                play_cue("listen")
            self.listener.listen_now(start_timeout_s, "voice_note", end_silence_ms, max_s)
            try:
                pcm = slot.get(timeout=start_timeout_s + max_s + 15)
            except queue.Empty:
                pcm = b""
        finally:
            self._confirm_slot = None
        if self.cues and pcm:
            play_cue("done")
        self._set("thinking" if self.in_turn() else self._idle_state())
        return pcm

    # --- listener events (reader thread) -----------------------------------

    def _on_event(self, ev: tuple) -> None:
        kind = ev[0]
        if kind in ("play_done", "play_started"):
            if self._player is not None:
                self._player.on_event(ev)
            return
        if kind == "barge_in":
            # The user talks over the answer: stop it; the child already
            # captures that speech as the next request.
            if self.channel.is_speaking:
                self.channel.stop_speaking()
            self._set("recording", tr("перебили"))
            return
        if kind == "ready":
            # A second "ready" means the child was restarted (it hung, e.g.
            # after sleep): whatever it was playing is gone.
            if self._player is not None and getattr(self._player, "is_playing", False):
                self._player.stop()
            self.engines = list(ev[1]) if len(ev) > 1 else []
            self._ready.set()
            pending, self._pending_activation = self._pending_activation, None
            if pending:
                self._listen(pending)
            else:
                self._set(self._idle_state())
        elif kind == "armed":
            if not self._busy.is_set():
                self._set(self._idle_state())
        elif kind == "wake":
            if self._confirm_slot is not None:
                return  # «Джарвис» inside a yes/no answer is not a new request
            if self.channel.is_speaking:
                self.channel.stop_speaking()  # barge-in
            if self.cues:
                play_cue("listen")
            self._set("recording", f"wake {ev[1]}")
        elif kind == "capture":
            self._set("continuation" if ev[1] == "continuation" else "recording")
        elif kind == "utterance":
            slot = self._confirm_slot
            if slot is not None:
                slot.put(ev[1])
            elif self._busy.is_set():
                # Said while Jarvis is thinking: «стоп» must not wait for the answer.
                threading.Thread(target=self._heard_while_busy, args=(ev[1], ev[2]), daemon=True).start()
            else:
                self._queue.put((ev[1], ev[2], None))
        elif kind == "no_speech":
            slot = self._confirm_slot
            if slot is not None:
                slot.put(b"")
            elif not self._busy.is_set():
                if self.cues and len(ev) > 1 and ev[1] != "confirm":
                    play_cue("done")  # silence: Jarvis stops listening, audibly
                self._set(self._idle_state(), tr("тишина — слушаю только «Джарвис»"))
        elif kind == "echo_delay":
            logger.info("echo path: %s ms (sharpness %s); echo canceller aligned", ev[1], ev[2])
        elif kind == "warning":
            logger.warning("wake word: %s", ev[1])
        elif kind == "level":
            if self.on_level:
                self.on_level(int(ev[1]))
        elif kind == "error":
            self._set("error", str(ev[1])[:200])
        elif kind == "stopped" and self._running:
            self._running = False
            self._set("error" if self.state == "error" else "off")

    # --- worker ------------------------------------------------------------

    def _work(self) -> None:
        while True:
            item = self._queue.get()
            if item is None:
                return
            pcm, source, heard = item
            self._busy.set()
            try:
                self._handle(pcm, source, heard)
            except Exception as exc:  # keep the loop alive
                logger.warning("hands-free turn failed: %s", exc, exc_info=True)
                self._set("error", str(exc)[:200])
            finally:
                self._busy.clear()

    def _heard_while_busy(self, pcm: bytes, source: str) -> None:
        try:
            heard = self.transcribe(pcm)
        except Exception as exc:
            logger.info("speech during a turn not recognized: %s", exc)
            return
        if is_stop_phrase(strip_wake_words(heard, self.wake_phrases)):
            self._exchange("user", heard)
            self.stop_turn()
            if self.cues:
                play_cue("done")
        else:
            self._queue.put((pcm, source, heard))

    def transcribe(self, pcm: bytes) -> str:
        wav = pcm_to_wav(pcm, AudioConfig(sample_rate=16000, channels=1))
        kwargs = {"language": self.language} if self.language and self.language != "auto" else {}
        result = self.channel.stt.transcribe(wav, **kwargs)
        if getattr(result, "error", "") and not result.text:
            raise RuntimeError(result.error)
        return (result.text or "").strip()

    def _handle(self, pcm: bytes, source: str, heard: str | None = None) -> None:
        turn = self._turn
        if heard is None:
            self._set("transcribing")
            heard = self.transcribe(pcm)
            if turn != self._turn:
                return  # stopped while the phrase was being recognized
        text = strip_wake_words(heard, self.wake_phrases)
        if not text:
            if heard and source == "wake_kw":
                # Only «Джарвис» was said: wait for the request itself.
                self._listen("wake")
                return
            self._set(self._idle_state())
            return
        if is_stop_phrase(text):
            self.agent.cancel()
            self.channel.stop_speaking()
            self._exchange("user", text)
            if self.cues:
                play_cue("done")
            self._set(self._idle_state(), tr("остановлено"))
            return
        self._exchange("user", text)
        self._set("thinking")
        set_channel = getattr(self.agent, "set_channel", None)
        if callable(set_channel):
            set_channel("voice")
        try:
            result = self.agent.process_message(text)
        finally:
            if callable(set_channel):
                set_channel("text")
        if turn != self._turn:
            return  # «Стоп»: nothing is said, the state is already set
        reply = getattr(result, "response", "") or ""
        self._exchange("assistant", reply)
        if not reply or not self._running:
            self._set(self._idle_state())
            return
        self._set("speaking")
        spoken = self.channel.speak(reply, block=True)
        interrupted = getattr(spoken, "error", None) == "interrupted"
        if interrupted or not self._running or turn != self._turn:
            return  # barge-in already started a new capture
        if self.continuation_s > 0 and self._queue.empty():
            self.listener.listen_now(self.continuation_s, "continuation")
            self._set("continuation")
        else:
            self._set(self._idle_state())

    # --- helpers -------------------------------------------------------------

    def _set(self, state: str, detail: str = "") -> None:
        self.state = state
        if self.on_state:
            try:
                self.on_state(state, detail)
            except Exception:  # pragma: no cover
                logger.debug("state callback failed", exc_info=True)

    def _exchange(self, role: str, text: str) -> None:
        if self.on_exchange:
            try:
                self.on_exchange(role, text)
            except Exception:  # pragma: no cover
                logger.debug("exchange callback failed", exc_info=True)
