"""Hands-free listening: wake word («Джарвис» / "Hey Jarvis"), end-of-speech, continuation.

Pipeline (all local, nothing leaves the PC until an utterance is complete)::

    mic 16 kHz, 80 ms frames ─► openWakeWord "hey_jarvis" ─────────────► wake
                               ├► Silero VAD ─► speech segment ─► Vosk (ru, offline)
                               │                 «джарвис» in the words ─► wake (phrase kept)
                               └► Silero VAD ─► speech start / end of phrase

With the Vosk engine the wake word is usually said together with the
request («Джарвис, открой блокнот»), so the capture starts from the speech
segment that contained it; the wake word is removed from the transcript
afterwards (:func:`strip_wake_words`). Vosk only runs while the VAD hears
speech, so silence costs almost nothing.

The microphone and the models run in a CHILD PROCESS: PortAudio segfaults
on some Windows drivers and must not take the GUI down. The child sends
events over a pipe; :class:`WakeWordListener` turns them into callbacks.

:class:`ListenerCore` is the pure state machine (no audio, no models), so
it is unit-tested with scripted scores.

States::

    armed ──wake──► capture ──end of phrase──► (utterance) ──► armed
      ▲                │ no speech in time ──► armed
      └── listen_now(s) (continuation window / push-to-talk) ──► capture
"""
from __future__ import annotations

import logging
import multiprocessing as _mp
import queue
import re
import threading
import time
from collections import deque
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable

from assistant.i18n import set_language, tr
from assistant.voice.draft import PATIENT_SOURCES, SILENT_SOURCES, DraftTap

logger = logging.getLogger(__name__)

SAMPLE_RATE = 16000
FRAME = 1280  # 80 ms, the frame size openWakeWord expects
FRAME_MS = FRAME * 1000 // SAMPLE_RATE
#: A word is finished within this time (1.2 s) when the text is taken over for editing.
CUT_WAIT_FRAMES = 15


@dataclass
class WakeConfig:
    model: str = "hey_jarvis"
    #: Wake score threshold (0..1). 0.5 is the openWakeWord default.
    threshold: float = 0.5
    #: Speech probability threshold for the Silero VAD.
    vad_threshold: float = 0.5
    #: Silence that ends a phrase.
    end_silence_ms: int = 900
    #: Speech needed before a phrase counts as started.
    min_speech_ms: int = 160
    #: After the wake word: how long to wait for the phrase to begin.
    start_timeout_s: float = 6.0
    #: Hard limit for one phrase.
    max_phrase_s: float = 20.0
    #: Audio kept from just before speech start (first syllable).
    pre_roll_ms: int = 400
    #: Ignore new wake detections for this long after one fired.
    refractory_s: float = 1.5
    #: The detector fires before the wake phrase ends ("Hey Jar…"): skip
    #: its tail until the first pause, at most this long.
    wake_tail_ms: int = 640
    input_device: int | str | None = None
    #: Wake engines: "vosk" (Russian words such as «Джарвис», offline
    #: speech recognition) and/or "openwakeword" ("Hey Jarvis").
    engines: tuple[str, ...] = ("vosk", "openwakeword")
    #: Wake phrases for the vosk engine (lower case, words from its vocabulary).
    phrases: tuple[str, ...] = ("джарвис",)
    #: Language of the offline model and of the messages of the child process.
    language: str = "ru"
    #: Vosk model folder ("" = ~/.config/jarvis/models/<model of the language>).
    vosk_model: str = ""
    #: False = no wake word at all; only listen_now (hotkey, continuation).
    wake_enabled: bool = True
    #: Silence that closes a speech segment while waiting for the wake word.
    segment_silence_ms: int = 1200
    #: Interrupting Jarvis while he speaks: "auto" = any speech, with echo
    #: cancellation (speakers); "headphones" = any speech, no echo
    #: cancellation; "wake" = only the wake word / hotkey.
    barge_in: str = "auto"
    #: Speech needed to interrupt, ms.
    barge_in_min_ms: int = 320
    #: Report the words of a phrase while it is being said (voice/draft.py).
    live_text: bool = False


#: Offline model per language. «Jarvis» said by a Spaniard is another set of sounds: the Russian
#: model misses it (measured on 12 phrases: 3 heard against 11 by the Spanish one).
VOSK_MODELS = {"ru": "vosk-model-small-ru-0.22", "es": "vosk-model-small-es-0.42"}
VOSK_MODEL_URL = "https://alphacephei.com/vosk/models/{}.zip"


def vosk_model_name(cfg: WakeConfig | None = None) -> str:
    return VOSK_MODELS.get(cfg.language if cfg is not None else "ru", VOSK_MODELS["ru"])


def vosk_model_dir(cfg: WakeConfig | None = None) -> Path:
    if cfg is not None and cfg.vosk_model:
        return Path(cfg.vosk_model).expanduser()
    return Path.home() / ".config" / "jarvis" / "models" / vosk_model_name(cfg)


def _norm_word(word: str) -> str:
    return word.lower().replace("ё", "е").strip(".,!?;:«»\"'")


def keyword_hit(words: list[str], phrases: tuple[str, ...] | list[str]) -> bool:
    """True if the recognized words contain a wake phrase (inflections allowed)."""
    ws = [_norm_word(w) for w in words if w.strip()]
    for phrase in phrases:
        parts = [_norm_word(p) for p in phrase.split() if p.strip()]
        if not parts:
            continue
        for i in range(len(ws) - len(parts) + 1):
            if all(_word_matches(ws[i + k], part) for k, part in enumerate(parts)):
                return True
    return False


def _word_matches(word: str, target: str) -> bool:
    if word == target:
        return True
    # «Джарвиса», «Джарвису»: the same stem plus a short ending.
    return len(target) > 4 and word.startswith(target) and len(word) - len(target) <= 2


_WAKE_PREFIX = re.compile(
    r"^\s*(?:(?:эй|хей|слушай|окей|ok|okay|hey|hi|oye|eh|ey|hola|escucha)[\s,!.]+)?(?:джарвис\w{0,2}|[jyhg]arvis)[\s,!.:;—-]*",
    re.IGNORECASE,
)


def strip_wake_words(text: str, phrases: tuple[str, ...] | list[str] = ()) -> str:
    """«Джарвис, сколько времени?» -> «сколько времени?» (the wake word is not the request)."""
    out = _WAKE_PREFIX.sub("", text or "", count=1)
    for phrase in phrases:
        if phrase and phrase.lower() not in ("джарвис", "jarvis"):
            out = re.sub(rf"^\s*{re.escape(phrase)}[\s,!.:;—-]*", "", out, count=1, flags=re.IGNORECASE)
    return out.strip()


class EndpointDetector:
    """Decides when a phrase starts and ends from per-frame VAD scores."""

    def __init__(self, cfg: WakeConfig, start_timeout_s: float, end_silence_ms: int | None = None,
                 max_phrase_s: float | None = None) -> None:
        """``end_silence_ms`` / ``max_phrase_s`` override the config for one
        capture (a voice message tolerates long pauses and runs for minutes)."""
        self.cfg = cfg
        self.start_frames_left = self.patience = max(1, int(start_timeout_s * 1000 / FRAME_MS))
        self.max_frames = int((max_phrase_s or cfg.max_phrase_s) * 1000 / FRAME_MS)
        self.need_speech = max(1, cfg.min_speech_ms // FRAME_MS)
        self.end_frames = max(1, (end_silence_ms or cfg.end_silence_ms) // FRAME_MS)
        self.speech_run = 0
        self.silence_run = 0
        self.started = False
        self.frames = 0

    def feed(self, speech_prob: float) -> str:
        """Returns 'wait', 'started', 'speech', 'end' or 'timeout'."""
        is_speech = speech_prob >= self.cfg.vad_threshold
        if not self.started:
            self.speech_run = self.speech_run + 1 if is_speech else 0
            if self.speech_run >= self.need_speech:
                self.started = True
                self.frames = self.speech_run
                return "started"
            self.start_frames_left -= 1
            return "timeout" if self.start_frames_left <= 0 else "wait"
        self.frames += 1
        self.silence_run = 0 if is_speech else self.silence_run + 1
        if self.silence_run >= self.end_frames or self.frames >= self.max_frames:
            return "end"
        return "speech"


class ListenerCore:
    """Wake word / capture state machine. Returns events per frame."""

    def __init__(self, cfg: WakeConfig) -> None:
        self.cfg = cfg
        self.state = "armed"
        self.paused = False
        self._endpoint: EndpointDetector | None = None
        self._pre = deque(maxlen=max(1, cfg.pre_roll_ms // FRAME_MS))
        self._phrase: list[bytes] = []
        self._last_wake = -1e9
        self._source = ""
        self._settle = 0
        self._cut: tuple[float, str, int] | None = None  # asked for, waiting for a gap in the speech
        #: The current speech segment while armed (for the vosk engine,
        #: whose wake word is part of the phrase: «Джарвис, открой …»).
        self._seg: list[bytes] = []
        self._seg_silence = 0

    # --- commands --------------------------------------------------------

    def listen_now(self, timeout_s: float, source: str = "continuation", end_silence_ms: int | None = None,
                   max_phrase_s: float | None = None) -> list[tuple]:
        """Capture a phrase without the wake word (continuation / push-to-talk / voice message)."""
        self._begin_capture(timeout_s, source, end_silence_ms, max_phrase_s)
        return [("capture", source)]

    def cut(self, timeout_s: float, source: str) -> list[tuple]:
        """The phrase so far is handed over and the microphone stays open for more.

        In the middle of speech it waits for the gap between words, but not long."""
        if self.state == "capture" and self._phrase and self._endpoint is not None \
                and self._endpoint.silence_run < 2:
            self._cut = (timeout_s, source, CUT_WAIT_FRAMES)
            return []
        return self._cut_now(timeout_s, source)

    def _cut_now(self, timeout_s: float, source: str) -> list[tuple]:
        said = b"".join(self._phrase) if self.state == "capture" else b""
        self._begin_capture(timeout_s, source)
        return ([("part", said)] if said else []) + [("capture", source)]

    @property
    def live_phrase(self) -> list[bytes]:
        """The frames of the phrase being said, if its text may be shown."""
        return self._phrase if self.state == "capture" and self._source not in SILENT_SOURCES else []

    @property
    def out_of_patience(self) -> bool:
        """Sound has been going on for as long as he waits for a phrase to begin."""
        return (self.state == "capture" and self._source not in PATIENT_SOURCES and self._endpoint is not None
                and self._endpoint.started and len(self._phrase) >= self._endpoint.patience)

    def give_up(self) -> list[tuple]:
        """Not one clear word: the same as silence."""
        return [("no_speech", self._source, "unclear"), *self.arm()]

    def arm(self) -> list[tuple]:
        self.state = "armed"
        self._cut = None
        self._endpoint = None
        self._phrase = []
        self._seg = []
        return [("armed",)]

    # --- audio -----------------------------------------------------------

    def process(self, frame: bytes, wake_score: float, speech_prob: float, now: float,
                keyword: bool = False) -> list[tuple]:
        events: list[tuple] = []
        if self.paused:
            return events
        if self.state == "armed":
            self._track_segment(frame, speech_prob)
            self._pre.append(frame)
            if not self.cfg.wake_enabled:
                return events
            if keyword and now - self._last_wake >= self.cfg.refractory_s:
                self._last_wake = now
                events.append(("wake", 1.0))
                self._capture_from_segment()
                events.append(("capture", "wake_kw"))
                return events
            if wake_score >= self.cfg.threshold and now - self._last_wake >= self.cfg.refractory_s:
                self._last_wake = now
                events.append(("wake", round(float(wake_score), 3)))
                self._begin_capture(self.cfg.start_timeout_s, "wake")
                # The wake phrase itself is not part of the request.
                self._pre.clear()
                self._settle = max(1, self.cfg.wake_tail_ms // FRAME_MS)
                events.append(("capture", "wake"))
            return events

        # capture
        assert self._endpoint is not None
        if self._settle > 0:
            # Still inside the wake phrase: drop frames until a pause.
            self._settle = 0 if speech_prob < self.cfg.vad_threshold else self._settle - 1
            return events
        verdict = self._endpoint.feed(speech_prob)
        if self._cut is not None:
            timeout_s, source, left = self._cut
            self._phrase.append(frame)
            if self._endpoint.silence_run >= 2 or left <= 0:
                return self._cut_now(timeout_s, source)
            self._cut = (timeout_s, source, left - 1)
            return events
        if verdict == "wait":
            self._pre.append(frame)
        elif verdict == "started":
            self._phrase = list(self._pre) + [frame]
            self._pre.clear()
            events.append(("speech_start",))
        elif verdict == "speech":
            self._phrase.append(frame)
        elif verdict == "end":
            self._phrase.append(frame)
            pcm = b"".join(self._phrase)
            events.append(("utterance", pcm, self._source))
            events.extend(self.arm())
        elif verdict == "timeout":
            events.append(("no_speech", self._source))
            events.extend(self.arm())
        return events

    def _track_segment(self, frame: bytes, speech_prob: float) -> None:
        is_speech = speech_prob >= self.cfg.vad_threshold
        limit = int(self.cfg.max_phrase_s * 1000 / FRAME_MS)
        if self._seg:
            self._seg.append(frame)
            self._seg_silence = 0 if is_speech else self._seg_silence + 1
            if self._seg_silence >= max(1, self.cfg.segment_silence_ms // FRAME_MS):
                self._seg = []
            elif len(self._seg) > limit:
                del self._seg[: len(self._seg) - limit]
        elif is_speech:
            self._seg = list(self._pre) + [frame]
            self._seg_silence = 0

    def barge_in(self, now: float) -> list[tuple]:
        """The user talks over Jarvis: capture from the start of that speech."""
        if self.state != "armed" or self.paused:
            return []
        self._last_wake = now  # the same words must not also count as a wake word
        self._capture_from_segment("barge")
        return [("barge_in",), ("capture", "barge")]

    def _capture_from_segment(self, source: str = "wake_kw") -> None:
        """Keyword wake / barge-in: the phrase so far starts the capture."""
        self._begin_capture(self.cfg.start_timeout_s, source)
        self._phrase = list(self._seg) or list(self._pre)
        assert self._endpoint is not None
        self._endpoint.started = True
        self._endpoint.frames = len(self._phrase)
        self._endpoint.silence_run = self._seg_silence
        self._seg = []
        self._pre.clear()

    def _begin_capture(self, timeout_s: float, source: str, end_silence_ms: int | None = None,
                       max_phrase_s: float | None = None) -> None:
        self.state = "capture"
        self._cut = None
        self._settle = 0
        self._source = source
        self._phrase = []
        self._endpoint = EndpointDetector(self.cfg, timeout_s, end_silence_ms, max_phrase_s)


# --- child process -------------------------------------------------------------


def models_ready(model: str = "hey_jarvis") -> bool:
    try:
        import os

        import openwakeword

        folder = os.path.join(os.path.dirname(openwakeword.__file__), "resources", "models")
        names = os.listdir(folder) if os.path.isdir(folder) else []
    except Exception:
        return False
    needed = ("embedding_model.onnx", "melspectrogram.onnx", "silero_vad.onnx")
    return all(n in names for n in needed) and any(n.startswith(model) and n.endswith(".onnx") for n in names)


def vosk_ready(cfg: WakeConfig | None = None) -> bool:
    try:
        import vosk  # noqa: F401
    except ImportError:
        return False
    return (vosk_model_dir(cfg) / "am" / "final.mdl").is_file()


def ensure_models(model: str = "hey_jarvis", cfg: WakeConfig | None = None) -> None:
    """Download missing models once: openWakeWord (~8 MB) and the Vosk model
    of the language (~40 MB) when the "vosk" engine is enabled."""
    if not models_ready(model):
        from openwakeword import utils

        utils.download_models(model_names=[model])
    if cfg is not None and "vosk" in cfg.engines and not vosk_ready(cfg):
        _download_vosk(vosk_model_dir(cfg))


def _download_vosk(target: Path) -> None:
    import io
    import urllib.request
    import zipfile

    try:
        import vosk  # noqa: F401
    except ImportError:
        logger.warning("vosk is not installed: the offline wake word is unavailable")
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    with urllib.request.urlopen(VOSK_MODEL_URL.format(target.name), timeout=120) as resp:  # noqa: S310 - fixed https URL
        data = resp.read()
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        root = target.parent.resolve()
        for member in zf.namelist():  # no path traversal out of the models folder
            if not (root / member).resolve().is_relative_to(root):
                raise RuntimeError("unsafe path in the Vosk archive")
        zf.extractall(root)


def _open_stream(pa: Any, device: int | str | None) -> Any:
    import pyaudio

    kwargs: dict[str, Any] = {"format": pyaudio.paInt16, "channels": 1, "rate": SAMPLE_RATE,
                              "input": True, "frames_per_buffer": FRAME}
    if isinstance(device, int):
        kwargs["input_device_index"] = device
    elif isinstance(device, str) and device.strip():
        needle = device.strip().lower()
        for i in range(pa.get_device_count()):
            info = pa.get_device_info_by_index(i)
            if info.get("maxInputChannels", 0) > 0 and needle in str(info.get("name", "")).lower():
                kwargs["input_device_index"] = i
                break
    return pa.open(**kwargs)


class FrameProcessor:
    """Models + :class:`ListenerCore` for one 80 ms frame at a time.

    Used by the microphone child process and, with WAV files, by tests.
    """

    def __init__(self, cfg: WakeConfig, warn: Callable[[str], None] | None = None) -> None:
        import json

        from openwakeword.vad import VAD

        self._json = json
        self.cfg = cfg
        self.core = ListenerCore(cfg)
        engines = set(cfg.engines)
        self.oww: Any = None
        self.key = ""
        if "openwakeword" in engines:
            from openwakeword.model import Model

            self.oww = Model(wakeword_models=[cfg.model], inference_framework="onnx")
            self.key = next(iter(self.oww.models))
        self.rec: Any = None
        words: Any = None
        if "vosk" in engines:
            try:
                import vosk

                vosk.SetLogLevel(-1)
                model = vosk.Model(str(vosk_model_dir(cfg)))
                self.rec = vosk.KaldiRecognizer(model, SAMPLE_RATE)
                words = vosk.KaldiRecognizer(model, SAMPLE_RATE)
                # The first decoding is slow (0.2 s), and only of something like speech: not in a phrase.
                words.AcceptWaveform(b"".join(((i * i * 7919) % 6001 - 3000).to_bytes(2, "little", signed=True)
                                              for i in range(SAMPLE_RATE)))
            except Exception as exc:  # engine missing: keep the other one
                if warn:
                    warn(tr("vosk недоступен: {0}: {1}", type(exc).__name__, exc))
        self.draft = DraftTap(words, cfg.vad_threshold, lambda word: keyword_hit([word], cfg.phrases))
        self.vad = VAD()
        self._init_playback(warn)
        self.feeding = False
        self.fed_silence = 0
        self.recent: deque[bytes] = deque(maxlen=max(1, cfg.pre_roll_ms // FRAME_MS))
        self.seg_end = max(1, cfg.segment_silence_ms // FRAME_MS)

    @property
    def active_engines(self) -> list[str]:
        return [name for name, on in (("vosk", self.rec is not None), ("openwakeword", self.oww is not None)) if on]

    # --- playback and echo ------------------------------------------------

    def _init_playback(self, warn: Callable[[str], None] | None) -> None:
        from assistant.voice.echo import (
            BARGE_MODES,
            BargeInConfig,
            BargeInDetector,
            DelayTracker,
            EchoCanceller,
            EchoLevel,
            RefTimeline,
            RenderQueue,
            aec_available,
        )

        mode = self.cfg.barge_in if self.cfg.barge_in in BARGE_MODES else "auto"
        self.aec: Any = None
        if mode == "auto":
            try:
                if not aec_available():
                    raise ImportError(tr("пакет livekit не установлен"))
                self.aec = EchoCanceller()
            except Exception as exc:
                if warn:
                    warn(tr("эхоподавление недоступно ({0}): перебивание только словом «Джарвис»", exc))
                mode = "wake"
        self.barge_mode = mode
        self.barge = BargeInDetector(BargeInConfig(min_ms=self.cfg.barge_in_min_ms)) if mode != "wake" else None
        self.render = RenderQueue()
        RenderQueue.warm_up()  # scipy import takes ~0.4 s: not on the first answer
        self.timeline = RefTimeline()
        self.delay = DelayTracker()
        self.echo_level = EchoLevel()
        self.playing = False
        self.echo_tail = 0
        #: The speaker chunk to write after this step (None = nothing to play).
        self.out_chunk: Any = None
        self.out_rate = 0

    @property
    def barge_allowed(self) -> bool:
        """Talking over Jarvis may interrupt him only when his echo is under control.

        Headphones mode: always. With speakers: once the echo path was measured
        (AEC3 aligned) or the microphone barely hears the speaker at all.
        Until then (the first ~2 s of the first answer) «Джарвис» still works.
        """
        if self.barge is None:
            return False
        if self.aec is None:
            return True
        return self.delay.measured is not None or self.echo_level.quiet

    def play(self, play_id: int, pcm: bytes, rate: int) -> None:
        self.render.add(play_id, pcm, rate)

    def stop_playback(self) -> list[tuple]:
        return self.render.flush()

    def step(self, data: bytes, now: float) -> list[tuple]:
        import numpy as np

        mic = np.frombuffer(data, dtype=np.int16)
        out, ref, events = self.render.next()
        if out is not None and not self.playing and self.barge is not None:
            self.barge.reset()  # a new answer starts
            self.delay.restart()
        self.playing = out is not None
        self.echo_tail = 7 if self.playing else max(0, self.echo_tail - 1)  # ~0.5 s of room echo
        echo_live = self.playing or self.echo_tail > 0
        if self.aec is not None and echo_live:
            samples = self.aec.process(mic, self.timeline.delayed(len(mic), self.delay.coarse))
            data = samples.tobytes()
        else:
            samples = mic
        self.timeline.push(ref)
        if self.playing:
            self.echo_level.feed(mic, self.timeline.delayed(len(mic), self.delay.coarse))
        if self.aec is not None and self.playing and self.delay.feed(mic, self.timeline):
            # A fresh AEC3 converges faster than one unlearning the old alignment.
            self.aec = type(self.aec)()
            if self.barge is not None:
                self.barge.hold()
            events = events + [("echo_delay", self.delay.measured * 1000 // 16000, round(self.delay.sharpness))]
        self.out_chunk, self.out_rate = out, self.render.rate
        events = events + self._analyze(samples, data, now)
        return events

    def _analyze(self, samples: Any, data: bytes, now: float) -> list[tuple]:
        import numpy as np

        core = self.core
        wake_on = core.state == "armed" and core.cfg.wake_enabled and not core.paused
        score = float(self.oww.predict(samples)[self.key]) if (wake_on and self.oww is not None) else 0.0
        barge_on = self.barge is not None and self.playing and core.state == "armed" and not core.paused
        need_vad = core.state == "capture" or (wake_on and self.rec is not None) or barge_on
        prob = float(self.vad.predict(samples, frame_size=640)) if need_vad else 0.0
        hit = False
        rec = self.rec
        if wake_on and rec is not None:
            if prob >= self.cfg.vad_threshold:
                if not self.feeding:
                    self.feeding = True
                    for old in self.recent:  # the start of the word
                        rec.AcceptWaveform(old)
                self.fed_silence = 0
            elif self.feeding:
                self.fed_silence += 1
            if self.feeding:
                if rec.AcceptWaveform(data):
                    words = self._json.loads(rec.Result()).get("text", "").split()
                else:
                    words = self._json.loads(rec.PartialResult()).get("partial", "").split()
                hit = keyword_hit(words, self.cfg.phrases)
                if hit or self.fed_silence >= self.seg_end:
                    rec.Reset()
                    self.feeding = False
        elif self.feeding and rec is not None:
            rec.Reset()
            self.feeding = False
        self.recent.append(data)
        events = core.process(data, score, prob, now, keyword=hit)
        if core.live_phrase or self.draft.fed:
            events = self.draft.step(core.live_phrase, prob, events)
            if not self.cfg.live_text:  # the words only tell whether somebody really speaks
                events = [ev for ev in events if ev[0] not in ("words", "pause", "settled")]
            if self.draft.rec is not None and not self.draft.clear and core.out_of_patience:
                self.draft.reset()
                events = events + core.give_up()
        if barge_on and not events:
            rms = float(np.sqrt(np.mean(samples.astype(np.float64) ** 2)))
            if self.barge.feed(prob, rms) and self.barge_allowed:
                events = core.barge_in(now)
        for ev in events:
            if ev[0] == "wake":
                if self.oww is not None:
                    self.oww.reset()  # forget the wake phrase, or it fires again
                if not hit:
                    self.vad.reset_states()
        if any(ev[0] in ("wake", "barge_in") for ev in events) and self.render.active:
            # Stop talking at once; the main process is told by the events.
            events = self.render.flush() + events
            self.playing = False
            self.out_chunk = None
        return events


class _Speaker:  # pragma: no cover - needs a sound card
    """Speaker stream of the listener child, written in lockstep with the mic.

    Opened only while Jarvis talks (an always-open stream keeps Windows from
    sleeping) and closed ~1.6 s after the last chunk, once the buffer drained.
    Closing discards buffered audio, so an interruption is silent at once.
    """

    IDLE_FRAMES = 20

    def __init__(self, pa: Any) -> None:
        self.pa = pa
        self.stream: Any = None
        self.rate = 0
        self.idle_frames = 0

    def write(self, chunk: Any, rate: int) -> None:
        import pyaudio

        if self.stream is None or rate != self.rate:
            self.cut()
            self.stream = self.pa.open(format=pyaudio.paInt16, channels=1, rate=rate, output=True,
                                       frames_per_buffer=len(chunk))
            self.rate = rate
            self.stream.write(bytes(2 * len(chunk)))  # one chunk of silence: no underrun at the start
        self.stream.write(chunk.tobytes())
        self.idle_frames = 0

    def idle(self) -> None:
        if self.stream is None:
            return
        self.idle_frames += 1
        if self.idle_frames > self.IDLE_FRAMES:
            self.cut()

    def cut(self) -> None:
        if self.stream is not None:
            try:
                self.stream.close()
            except Exception:
                pass
        self.stream = None
        self.idle_frames = 0


def _listener_child(conn: Any, cfg_dict: dict[str, Any]) -> None:  # pragma: no cover - needs a microphone
    """Child process: microphone -> models -> events through ``conn``."""
    try:
        import numpy as np
        import pyaudio

        cfg = WakeConfig(**cfg_dict)
        set_language(cfg.language)  # a new process starts with the default one
        frames = FrameProcessor(cfg, warn=lambda text: conn.send(("warning", text)))
        core = frames.core
        pa = pyaudio.PyAudio()
        stream = _open_stream(pa, cfg.input_device)
        conn.send(("ready", frames.active_engines))
        speaker = _Speaker(pa)
        level_t = 0.0
        while True:
            while conn.poll():
                cmd = conn.recv()
                if cmd[0] == "quit":
                    raise SystemExit(0)
                if cmd[0] == "listen":
                    extra = (int(cmd[3]) if len(cmd) > 3 and cmd[3] else None,
                             float(cmd[4]) if len(cmd) > 4 and cmd[4] else None)
                    for ev in core.listen_now(float(cmd[1]), str(cmd[2]) if len(cmd) > 2 else "continuation", *extra):
                        conn.send(ev)
                elif cmd[0] == "cut":
                    for ev in core.cut(float(cmd[1]), str(cmd[2])):
                        conn.send(ev)
                elif cmd[0] == "live_text":
                    frames.cfg.live_text = bool(cmd[1])
                    frames.draft.reset()
                elif cmd[0] == "arm":
                    for ev in core.arm():
                        conn.send(ev)
                elif cmd[0] == "pause":
                    core.paused = bool(cmd[1])
                elif cmd[0] == "wake_enabled":
                    core.cfg.wake_enabled = bool(cmd[1])
                elif cmd[0] == "play":
                    frames.play(int(cmd[1]), cmd[3], int(cmd[2]))
                elif cmd[0] == "stop_play":
                    for ev in frames.stop_playback():
                        conn.send(ev)
                    speaker.cut()
            data = stream.read(FRAME, exception_on_overflow=False)
            now = time.monotonic()
            events = frames.step(data, now)
            if frames.out_chunk is not None:
                speaker.write(frames.out_chunk, frames.out_rate)
            elif any(ev[0] == "play_done" and not ev[2] for ev in events):
                speaker.cut()  # interrupted: drop what is still buffered
            else:
                speaker.idle()
            for ev in events:
                conn.send(ev)
            if now - level_t > 0.25:
                level_t = now
                samples = np.frombuffer(data, dtype=np.int16)
                conn.send(("level", int(np.sqrt(np.mean(samples.astype(np.float32) ** 2)))))
        speaker.cut()
    except SystemExit:
        pass
    except BaseException as exc:  # noqa: BLE001 - report instead of dying silently
        try:
            conn.send(("error", f"{type(exc).__name__}: {exc}"))
        except Exception:
            pass
    finally:
        try:
            conn.close()
        except Exception:
            pass


# --- parent side ---------------------------------------------------------------

EventHandler = Callable[[tuple], None]


class WakeWordListener:
    """Runs the listener child and forwards its events to ``on_event``.

    Events: ("ready",) ("armed",) ("wake", score) ("capture", source)
    ("speech_start",) ("utterance", pcm, source) ("no_speech", source)
    ("level", rms) ("error", text) ("stopped",); with playback through the
    child: ("play_started", id) ("play_done", id, completed) ("barge_in",);
    with ``live_text`` also ("words", part, text) ("pause", part, pcm)
    ("settled", part), and ("part", pcm) after :meth:`cut`;
    ("warning", text) also when a hung child is restarted.

    Threading: commands go through one sender thread, so any thread (GUI
    hotkey, worker playing an answer, the reader handling a wake event) may
    call them without blocking. The reader thread only reads; it never
    writes to the pipe. Writing from the reader used to deadlock the pipe
    while a long answer was being sent: the reader waited for the child to
    read, the child waited for the reader to take its events, and the
    microphone stopped for good.
    """

    #: no event for this long after "ready" means the child hangs (the
    #: level heartbeat comes every 0.25 s). Typical cause: the laptop slept;
    #: after resume a PortAudio input stream may never deliver audio again,
    #: read() blocks forever and the microphone stays taken.
    STALL_S = 6.0
    #: a (re)started child must say "ready" within this time (models load)
    READY_S = 60.0
    #: at most this many automatic restarts within RESTART_WINDOW_S
    MAX_RESTARTS = 3
    RESTART_WINDOW_S = 120.0

    def __init__(self, cfg: WakeConfig | None = None, on_event: EventHandler | None = None) -> None:
        self.cfg = cfg or WakeConfig()
        self.on_event = on_event
        self._proc: Any = None
        self._conn: Any = None
        self._reader: threading.Thread | None = None
        self._sender: threading.Thread | None = None
        self._outbox: queue.Queue[Any] = queue.Queue()
        self._lock = threading.Lock()
        self._stopping = False
        self._restarts: deque[float] = deque()

    @property
    def running(self) -> bool:
        return self._proc is not None and self._proc.is_alive()

    def _make_process(self, conn: Any) -> Any:
        return _mp.Process(target=_listener_child, args=(conn, asdict(self.cfg)), daemon=True)

    def _spawn(self) -> None:
        parent, child = _mp.Pipe(duplex=True)
        proc = self._make_process(child)
        proc.start()
        self._release_child_end(child)
        self._conn, self._proc = parent, proc

    @staticmethod
    def _release_child_end(child: Any) -> None:
        child.close()  # the child process has its own copy

    def start(self) -> None:
        with self._lock:
            if self.running:
                return
            self._stopping = False
            self._outbox = queue.Queue()
            self._spawn()
            self._sender = threading.Thread(target=self._send_loop, args=(self._outbox,),
                                            daemon=True, name="wakeword-sender")
            self._sender.start()
            self._reader = threading.Thread(target=self._read_loop, daemon=True, name="wakeword-reader")
            self._reader.start()

    def _send_loop(self, outbox: queue.Queue[Any]) -> None:
        while True:
            cmd = outbox.get()
            if cmd is None:
                return
            conn = self._conn
            if conn is None:
                continue
            try:
                conn.send(cmd)
            except (OSError, EOFError, BrokenPipeError, ValueError):
                pass  # the child is gone or being restarted: the command is moot

    def _read_loop(self) -> None:
        conn, proc = self._conn, self._proc
        ready = False
        last = time.monotonic()
        while True:
            try:
                if not conn.poll(0.5):
                    if proc is not None and not proc.is_alive():
                        code = proc.exitcode
                        if code not in (0, None) and not self._stopping:
                            self._emit(("error", tr("процесс микрофона завершился с кодом {0}", code)))
                        break
                    quiet = time.monotonic() - last
                    if not self._stopping and quiet > (self.STALL_S if ready else self.READY_S):
                        if not self._restart_hung():
                            break
                        conn, proc = self._conn, self._proc
                        ready = False
                        last = time.monotonic()
                    continue
                event = conn.recv()
            except (EOFError, OSError):
                break
            last = time.monotonic()
            if event and event[0] == "ready":
                ready = True
            self._emit(event)
        self._emit(("stopped",))

    def _restart_hung(self) -> bool:
        """Replace a child that stopped answering; False if it keeps hanging."""
        now = time.monotonic()
        while self._restarts and now - self._restarts[0] > self.RESTART_WINDOW_S:
            self._restarts.popleft()
        if len(self._restarts) >= self.MAX_RESTARTS:
            logger.error("wake word listener keeps hanging; giving up")
            self._emit(("error", tr("микрофон не отвечает; выключите и включите голосовую активацию")))
            self._kill()
            return False
        self._restarts.append(now)
        logger.warning("wake word listener stopped answering; restarting it")
        self._emit(("warning", tr("микрофон завис — перезапуск")))
        with self._lock:
            if self._stopping:
                return False
            self._kill()
            self._spawn()
        return True

    def _kill(self) -> None:
        proc, conn = self._proc, self._conn
        if proc is not None and proc.is_alive():
            proc.terminate()
            proc.join(2.0)
        try:
            if conn is not None:
                conn.close()
        except Exception:
            pass

    def _emit(self, event: tuple) -> None:
        if self.on_event is None:
            return
        try:
            self.on_event(event)
        except Exception:  # pragma: no cover - a UI bug must not kill the reader
            logger.warning("wake word event handler failed", exc_info=True)

    def _send(self, *cmd: Any) -> None:
        """Queue a command for the child; never blocks."""
        self._outbox.put(cmd)

    def listen_now(self, seconds: float, source: str = "continuation", end_silence_ms: int | None = None,
                   max_phrase_s: float | None = None) -> None:
        """Capture one phrase; ``seconds`` = how long to wait for it to begin."""
        self._send("listen", float(seconds), source, int(end_silence_ms or 0), float(max_phrase_s or 0))

    def arm(self) -> None:
        self._send("arm")

    def cut(self, seconds: float, source: str) -> None:
        """Take the phrase so far (event "part") and go on listening."""
        self._send("cut", float(seconds), source)

    def set_live_text(self, on: bool) -> None:
        self.cfg.live_text = bool(on)
        self._send("live_text", bool(on))

    def pause(self, paused: bool = True) -> None:
        self._send("pause", paused)

    def set_wake_enabled(self, enabled: bool) -> None:
        self.cfg.wake_enabled = bool(enabled)
        self._send("wake_enabled", bool(enabled))

    @property
    def plays_audio(self) -> bool:
        """Answers are played by the child (echo cancellation / barge-in)."""
        return self.cfg.barge_in in ("auto", "headphones")

    def play(self, play_id: int, pcm: bytes, rate: int) -> None:
        """Queue 16-bit mono PCM for the speaker; events play_started / play_done."""
        self._send("play", int(play_id), int(rate), bytes(pcm))

    def stop_play(self) -> None:
        self._send("stop_play")

    def stop(self) -> None:
        with self._lock:
            self._stopping = True
            self._send("quit")
            self._outbox.put(None)
            sender = self._sender
            if sender is not None and sender is not threading.current_thread():
                sender.join(3.0)
            self._sender = None
            proc = self._proc
            if proc is not None:
                proc.join(3.0)
                if proc.is_alive():
                    proc.terminate()
                    proc.join(2.0)
            self._proc = None
            try:
                if self._conn is not None:
                    self._conn.close()
            except Exception:
                pass
            self._conn = None
