"""Echo cancellation and barge-in: interrupting Jarvis while he speaks.

While hands-free mode is on, answers are played by the microphone child
process itself (see ``wakeword._listener_child``): it writes the speaker
audio and reads the microphone in lockstep, so it knows sample-exactly what
was played and when. That is what an echo canceller needs.

Pipeline per 80 ms microphone frame during playback::

    mic ──► EchoCanceller (WebRTC AEC3, reference = what we played,
            delayed by DelayTracker's coarse estimate) ──► cleaned audio
    cleaned ──► Silero VAD + BargeInDetector ──► "barge_in"
    cleaned ──► wake word engines (Jarvis' own «Джарвис» cannot wake him)

* WebRTC AEC3 (from the ``livekit`` package, runs locally) estimates the
  remaining echo delay itself, but only up to ~400 ms (measured: 24 dB echo
  reduction for 100-400 ms, 2 dB at 600 ms). Sound cards differ, so
  :class:`DelayTracker` measures the real speaker→microphone delay with
  GCC-PHAT while Jarvis speaks and shifts the reference so AEC3 is left
  with ~120 ms.
* :class:`BargeInDetector` needs a run of speech frames on the *cleaned*
  signal whose energy is clearly above the residual echo, after a short
  grace period while AEC3 converges.
* Mode ``headphones``: no echo reaches the microphone, so the detector runs
  on the raw signal (no AEC needed).

Many laptop microphones (e.g. Intel Smart Sound arrays) already cancel the
system's own playback in the driver; then AEC3 simply finds no echo.
"""
from __future__ import annotations

import logging
from collections import deque
from dataclasses import dataclass

import numpy as np

logger = logging.getLogger(__name__)

RATE = 16000
SUB = 160  # 10 ms: the frame size WebRTC APM works with

BARGE_MODES = ("auto", "headphones", "wake")


def aec_available() -> bool:
    try:
        from livekit.rtc.apm import AudioProcessingModule  # noqa: F401
    except Exception:
        return False
    return True


# --- reference timeline ----------------------------------------------------------


class RefTimeline:
    """What was sent to the speaker, on the microphone's sample clock.

    ``push(ref)`` is called right after each microphone frame is read, with
    the 16 kHz reference of the chunk written to the speaker at that moment.
    ``window(end, n)`` returns the reference that ended ``end`` samples ago.
    """

    def __init__(self, seconds: float = 4.0) -> None:
        self.buf = np.zeros(int(seconds * RATE), dtype=np.int16)
        self.pos = 0  # total samples pushed

    def push(self, ref: np.ndarray) -> None:
        n = len(ref)
        self.buf = np.roll(self.buf, -n)
        self.buf[-n:] = ref
        self.pos += n

    def delayed(self, n: int, delay: int) -> np.ndarray:
        """The latest ``n`` samples, shifted back by ``delay`` samples."""
        delay = max(0, min(int(delay), len(self.buf) - n))
        end = len(self.buf) - delay
        return self.buf[end - n:end]


# --- delay estimation ------------------------------------------------------------


def gcc_phat(a: np.ndarray, b: np.ndarray, max_lag: int) -> tuple[int, float]:
    """Lag ``k`` in [0, max_lag] where ``a[n + k]`` best matches ``b[n]``, and peak sharpness.

    GCC-PHAT whitens the spectrum, so speech correlates as a sharp peak even
    through a room and a small speaker. Sharpness = peak / mean |cc| (noise ~3-5).
    """
    x = a.astype(np.float64) - a.mean()
    y = b.astype(np.float64) - b.mean()
    n = 1 << int(np.ceil(np.log2(len(x) + len(y))))
    spec = np.fft.rfft(x, n) * np.conj(np.fft.rfft(y, n))
    spec /= np.abs(spec) + 1e-12
    cc = np.fft.irfft(spec, n)[: max_lag + 1]
    if not np.any(cc):
        return 0, 0.0
    k = int(np.argmax(cc))
    return k, float(cc[k] / (np.mean(np.abs(cc)) + 1e-12))


class DelayTracker:
    """Keeps the speaker→microphone delay that AEC3 has to handle small.

    Call :meth:`feed` with each microphone frame *after* the reference chunk
    written in the same step was pushed to the timeline. A shift is applied
    only when two measurements in a row agree: the user's own voice
    (double-talk) produces weak, scattered peaks.
    """

    #: Leave AEC3 this much delay to find itself (it works up to ~400 ms).
    MARGIN_MS = 120
    #: Below this AEC3 copies on its own: shifting would only make it re-converge.
    SHIFT_ABOVE_MS = 320
    WINDOW_S = 1.5
    EVERY_S = 0.75
    #: GCC-PHAT sharpness of a real echo path (clean echo 30-50, double-talk 7-17).
    MIN_SHARPNESS = 12.0
    AGREE_MS = 40

    def __init__(self, max_delay_ms: int = 1200, lead_ms: int = 80) -> None:
        self.max_delay = int(max_delay_ms * RATE / 1000)
        #: The canceller gets the reference this much earlier than the timeline
        #: the delay is measured on (it runs before the current chunk is pushed).
        self.lead = int(lead_ms * RATE / 1000)
        self.coarse = 0  # samples the reference is shifted by
        self.measured: int | None = None
        self.sharpness = 0.0
        self._last: int | None = None
        self._mic: deque[np.ndarray] = deque(maxlen=int(self.WINDOW_S * RATE / 1280))
        self._since = 0

    def restart(self) -> None:
        """New playback: keep the delay, forget the audio window."""
        self._mic.clear()
        self._since = 0
        self._last = None

    def feed(self, mic: np.ndarray, timeline: RefTimeline) -> bool:
        """Returns True when ``coarse`` changed."""
        self._mic.append(mic)
        self._since += len(mic)
        if self._since < self.EVERY_S * RATE or len(self._mic) < self._mic.maxlen:
            return False
        self._since = 0
        mic_win = np.concatenate(self._mic)
        span = self.max_delay
        # ref_win covers [now - len(mic) - span, now); mic[i] holds ref_win[i + span - d].
        ref_win = timeline.delayed(len(mic_win) + span, 0)
        if not np.any(ref_win[-len(mic_win):]):
            return False  # nothing was played in this window
        shift, sharp = gcc_phat(ref_win, mic_win, span)
        if sharp < self.MIN_SHARPNESS:
            self._last = None
            return False
        delay = span - shift  # samples by which the echo trails what was played
        agree = self._last is not None and abs(delay - self._last) <= self.AGREE_MS * RATE // 1000
        self._last = delay
        if not agree:
            return False
        self.measured, self.sharpness = delay, sharp
        aec_delay = delay - self.lead  # what AEC3 would have to bridge without a shift
        if aec_delay <= self.SHIFT_ABOVE_MS * RATE // 1000:
            target = 0
        else:
            target = max(0, aec_delay - int(self.MARGIN_MS * RATE / 1000))
        if abs(target - self.coarse) > int(0.08 * RATE):
            logger.info("echo delay %d ms (sharpness %.0f): reference shifted by %d ms",
                        delay * 1000 // RATE, sharp, target * 1000 // RATE)
            self.coarse = target
            return True
        return False


# --- echo canceller ----------------------------------------------------------------


class EchoCanceller:
    """WebRTC AEC3 (+ high-pass) over 80 ms frames, 10 ms at a time."""

    def __init__(self) -> None:
        from livekit.rtc import AudioFrame
        from livekit.rtc.apm import AudioProcessingModule

        self._frame = AudioFrame
        self._apm = AudioProcessingModule(echo_cancellation=True, high_pass_filter=True)

    def process(self, mic: np.ndarray, ref: np.ndarray, delay_hint_ms: int = 0) -> np.ndarray:
        out = np.empty_like(mic)
        hint = max(0, min(int(delay_hint_ms), 400))
        for i in range(0, len(mic), SUB):
            r = self._frame(ref[i:i + SUB].tobytes(), RATE, 1, SUB)
            self._apm.process_reverse_stream(r)
            self._apm.set_stream_delay_ms(hint)
            f = self._frame(mic[i:i + SUB].tobytes(), RATE, 1, SUB)
            self._apm.process_stream(f)
            out[i:i + SUB] = np.frombuffer(bytes(f.data.cast("B")), dtype=np.int16)
        return out


class EchoLevel:
    """How loud the speaker is in the raw microphone, over the last ~3 s of playback.

    Many laptop microphones cancel the system's playback in the driver (this
    one: -80 dB). Then there is no echo to align and barge-in is safe at once.
    """

    QUIET_DB = -45.0

    def __init__(self, frames: int = 40) -> None:
        self.mic: deque[float] = deque(maxlen=frames)
        self.ref: deque[float] = deque(maxlen=frames)

    def feed(self, mic: np.ndarray, ref: np.ndarray) -> None:
        self.mic.append(float(np.sum(mic.astype(np.float64) ** 2)))
        self.ref.append(float(np.sum(ref.astype(np.float64) ** 2)))

    @property
    def ratio_db(self) -> float | None:
        ref = sum(self.ref)
        if sum(1 for r in self.ref if r > 300.0 ** 2 * 1280) < 10:  # ~0.8 s of real speech played
            return None
        return float(10 * np.log10((sum(self.mic) + 1.0) / ref))

    @property
    def quiet(self) -> bool:
        ratio = self.ratio_db
        return ratio is not None and ratio < self.QUIET_DB


# --- barge-in decision ---------------------------------------------------------------


@dataclass
class BargeInConfig:
    #: Speech needed to interrupt (k of the last n frames), ms.
    min_ms: int = 320
    #: No interruption right after playback starts: AEC3 is converging.
    grace_ms: int = 500
    vad_threshold: float = 0.5
    #: Speech must be this many times louder than the residual echo.
    floor_ratio: float = 2.5
    #: Absolute minimum RMS of interrupting speech (int16 units).
    min_rms: float = 60.0


class BargeInDetector:
    """Decides "the user is talking over Jarvis" from cleaned frames."""

    def __init__(self, cfg: BargeInConfig | None = None, frame_ms: int = 80) -> None:
        self.cfg = cfg or BargeInConfig()
        self.need = max(2, round(self.cfg.min_ms / frame_ms))
        self.grace = max(0, round(self.cfg.grace_ms / frame_ms))
        self.reset()

    def reset(self) -> None:
        self.frames = 0
        self.quiet_until = self.grace
        self.recent: deque[bool] = deque(maxlen=self.need + 1)
        self.floor: deque[float] = deque(maxlen=25)  # residual echo RMS, last ~2 s

    def hold(self, ms: int = 1500, frame_ms: int = 80) -> None:
        """No decision for a while: the echo path changed (AEC3 re-converges)."""
        self.quiet_until = self.frames + max(1, round(ms / frame_ms))
        self.recent.clear()

    def feed(self, speech_prob: float, rms: float) -> bool:
        """One frame during playback. True = interrupt now."""
        self.frames += 1
        speechy = speech_prob >= self.cfg.vad_threshold
        if not speechy:
            self.floor.append(rms)
        floor = float(np.median(self.floor)) if self.floor else 0.0
        loud = rms >= max(self.cfg.min_rms, floor * self.cfg.floor_ratio)
        self.recent.append(speechy and loud)
        if self.frames <= self.quiet_until:
            return False
        if sum(self.recent) >= self.need:
            self.recent.clear()
            return True
        return False


# --- playback queue (child side) ----------------------------------------------------------


def resample_to_16k(pcm: np.ndarray, rate: int) -> np.ndarray:
    if rate == RATE:
        return pcm.astype(np.int16)
    from math import gcd

    from scipy.signal import resample_poly

    g = gcd(RATE, rate)
    return resample_poly(pcm.astype(np.float32), RATE // g, rate // g).clip(-32768, 32767).astype(np.int16)


class RenderQueue:
    """Queued answers: per 80 ms step, the speaker chunk and its 16 kHz reference."""

    def __init__(self, frame_s: float = 0.08) -> None:
        self.frame_s = frame_s
        self.items: deque[dict] = deque()
        self.rate = 0

    @property
    def active(self) -> bool:
        return bool(self.items)

    @staticmethod
    def warm_up() -> None:
        resample_to_16k(np.zeros(441, dtype=np.int16), 22050)

    def add(self, play_id: int, pcm: bytes, rate: int) -> None:
        audio = np.frombuffer(pcm, dtype=np.int16)
        self.items.append({"id": play_id, "rate": int(rate), "out": audio,
                           "ref": resample_to_16k(audio, rate), "pos": 0, "started": False})

    def next(self) -> tuple[np.ndarray | None, np.ndarray, list[tuple]]:
        """(speaker chunk or None when idle, 16 kHz reference, events)."""
        ref_n = int(RATE * self.frame_s)
        events: list[tuple] = []
        if not self.items:
            return None, np.zeros(ref_n, dtype=np.int16), events
        item = self.items[0]
        rate = item["rate"]
        self.rate = rate
        out_n = int(round(rate * self.frame_s))
        k = item["pos"]
        if not item["started"]:
            item["started"] = True
            events.append(("play_started", item["id"]))
        out = item["out"][k * out_n:(k + 1) * out_n]
        ref = item["ref"][k * ref_n:(k + 1) * ref_n]
        item["pos"] += 1
        if len(out) < out_n:
            out = np.concatenate([out, np.zeros(out_n - len(out), dtype=np.int16)])
        if len(ref) < ref_n:
            ref = np.concatenate([ref, np.zeros(ref_n - len(ref), dtype=np.int16)])
        if item["pos"] * out_n >= len(item["out"]):
            self.items.popleft()
            events.append(("play_done", item["id"], True))
        return out, ref, events

    def flush(self) -> list[tuple]:
        events = [("play_done", item["id"], False) for item in self.items]
        self.items.clear()
        return events
