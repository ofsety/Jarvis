"""Barge-in: echo cancellation, delay tracking, the detector and playback through the listener.

The acoustic tests build a simulated speaker→room→microphone path (delay,
150 ms reverb, soft clipping of a small speaker, noise) from the recorded
fixtures: «Джарвис, сколько времени?» is Jarvis' answer (far end),
«Пожарный приехал быстро» is the user talking over it (near end).
"""
from __future__ import annotations

import threading
import time
import wave
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from assistant.voice.echo import (
    BargeInConfig,
    BargeInDetector,
    DelayTracker,
    RefTimeline,
    RenderQueue,
    aec_available,
    gcc_phat,
    resample_to_16k,
)

FIXTURES = Path(__file__).parent.parent / "fixtures"
FR = 1280


def load(name: str) -> np.ndarray:
    with wave.open(str(FIXTURES / name)) as w:
        return np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float64)


def room(seed: int = 3) -> np.ndarray:
    rng = np.random.default_rng(seed)
    t = np.arange(2400)
    rir = rng.standard_normal(len(t)) * np.exp(-t / 480.0)
    rir[0] = 3
    return rir / (np.abs(rir).sum() / 2.2)


def echo_of(ref: np.ndarray, delay_ms: int, gain: float = 0.6) -> np.ndarray:
    from scipy.signal import fftconvolve

    e = fftconvolve(ref, room())[: len(ref)] * gain
    e = 9000 * np.tanh(e / 9000)
    d = delay_ms * 16
    return np.concatenate([np.zeros(d), e])[: len(ref)]


def far_signal(repeats: int = 4) -> np.ndarray:
    far = load("dzharvis_ru.wav")
    gap = np.zeros(4000)
    return np.concatenate([np.concatenate([far, gap]) for _ in range(repeats)])


# --- pure parts ---------------------------------------------------------------------


def test_gcc_phat_finds_the_delay_through_a_room() -> None:
    ref = far_signal(2)
    mic = echo_of(ref, 300) + np.random.default_rng(0).standard_normal(len(ref)) * 20
    span = 16000
    lag, sharp = gcc_phat(np.concatenate([np.zeros(span), ref])[: len(mic) + span], mic, span)
    assert abs((span - lag) / 16 - 300) <= 2 and sharp > 12


def test_ref_timeline_shift() -> None:
    tl = RefTimeline(seconds=1)
    for k in range(5):
        tl.push(np.full(FR, k, dtype=np.int16))
    assert tl.delayed(FR, 0)[0] == 4 and tl.delayed(FR, FR)[0] == 3 and tl.delayed(FR, 3 * FR)[-1] == 1


def test_delay_tracker_measures_and_needs_agreement() -> None:
    ref = far_signal(4).astype(np.int16)
    mic = (echo_of(ref.astype(np.float64), 700)).astype(np.int16)
    tl, dt = RefTimeline(), DelayTracker()
    changed_at = []
    for k in range(len(ref) // FR):
        tl.push(ref[k * FR:(k + 1) * FR])
        if dt.feed(mic[k * FR:(k + 1) * FR], tl):
            changed_at.append(k)
    assert len(changed_at) == 1  # one shift, not a new one on every measurement
    assert abs(dt.measured / 16 - 700) <= 85  # within one frame (the reference is pushed per frame)
    # AEC3 would face measured - 80 ms (lead): over 320 ms, so the reference is shifted to leave 120 ms
    assert dt.coarse == dt.measured - 80 * 16 - 120 * 16


def test_delay_tracker_ignores_silence_and_noise() -> None:
    tl, dt = RefTimeline(), DelayTracker()
    rng = np.random.default_rng(1)
    for _ in range(80):
        tl.push(np.zeros(FR, dtype=np.int16))
        assert not dt.feed((rng.standard_normal(FR) * 300).astype(np.int16), tl)
    assert dt.coarse == 0 and dt.measured is None


class TestBargeInDetector:
    def test_needs_sustained_loud_speech_after_grace(self) -> None:
        det = BargeInDetector(BargeInConfig(min_ms=320, grace_ms=480))
        fired = [det.feed(0.1, 40.0) for _ in range(6)]  # grace: residual echo only
        fired += [det.feed(0.9, 900.0) for _ in range(5)]
        assert fired.index(True) == 6 + 3  # the 4th speech frame (4 x 80 ms = 320 ms)

    def test_speech_as_quiet_as_the_residual_echo_is_ignored(self) -> None:
        det = BargeInDetector(BargeInConfig(grace_ms=0))
        for _ in range(10):
            det.feed(0.1, 300.0)  # residual echo floor ~300
        assert not any(det.feed(0.9, 500.0) for _ in range(10))  # < 2.5 x floor
        assert any(det.feed(0.9, 1200.0) for _ in range(5))

    def test_short_sounds_do_not_interrupt(self) -> None:
        det = BargeInDetector(BargeInConfig(grace_ms=0))
        pattern = [0.9, 0.9, 0.1, 0.1, 0.9, 0.1, 0.1, 0.9, 0.9, 0.1, 0.1] * 3  # «угу», coughs
        assert not any(det.feed(p, 1000.0 if p > 0.5 else 50.0) for p in pattern)

    def test_hold_after_echo_path_change(self) -> None:
        det = BargeInDetector(BargeInConfig(grace_ms=0))
        det.hold(800)
        assert not any(det.feed(0.9, 2000.0) for _ in range(10))
        assert any(det.feed(0.9, 2000.0) for _ in range(5))


class TestRenderQueue:
    def test_chunks_reference_and_events(self) -> None:
        q = RenderQueue()
        pcm = (np.arange(22050) % 100).astype(np.int16).tobytes()  # 1 s at 22.05 kHz
        q.add(7, pcm, 22050)
        out, ref, ev = q.next()
        assert len(out) == 1764 and len(ref) == 1280 and ev == [("play_started", 7)]
        chunks = 1
        while q.active:
            out, ref, ev = q.next()
            chunks += 1
        assert chunks == 13 and ev[-1] == ("play_done", 7, True) and len(out) == 1764
        assert q.next()[0] is None

    def test_flush_reports_interrupted(self) -> None:
        q = RenderQueue()
        q.add(1, bytes(32000), 16000)
        q.add(2, bytes(32000), 16000)
        q.next()
        assert q.flush() == [("play_done", 1, False), ("play_done", 2, False)] and not q.active

    def test_resample(self) -> None:
        assert len(resample_to_16k(np.zeros(22050, dtype=np.int16), 22050)) == 16000


# --- AEC3 on a simulated echo path -------------------------------------------------------

needs_aec = pytest.mark.skipif(not aec_available(), reason="livekit (WebRTC AEC3) not installed")


@needs_aec
def test_aec_removes_echo_and_keeps_the_user() -> None:
    from assistant.voice.echo import EchoCanceller

    ref = far_signal(5)
    near = load("not_wake_ru.wav") * 0.5
    mic = echo_of(ref, 200) + np.random.default_rng(2).standard_normal(len(ref)) * 15
    at = len(ref) - len(near) - 8000
    talk = mic.copy()
    talk[at:at + len(near)] += near
    ref16, mic16 = ref.astype(np.int16), talk.clip(-32768, 32767).astype(np.int16)
    aec = EchoCanceller()
    out = np.concatenate([aec.process(mic16[i:i + FR], ref16[i:i + FR]) for i in range(0, len(ref) - FR + 1, FR)])
    p = lambda x: float(np.mean(x.astype(np.float64) ** 2)) + 1e-9  # noqa: E731
    echo_part = slice(32000, at - 4000)  # after convergence, before the user talks
    erle = 10 * np.log10(p(mic16[echo_part]) / p(out[echo_part]))
    user_part = slice(at, at + len(near))
    kept = 10 * np.log10(p(out[user_part]) / p(near))
    assert erle > 15, erle  # measured ~24 dB
    assert kept > -6, kept  # the user's voice survives


# --- the whole FrameProcessor: playback, echo, barge-in --------------------------------------

from assistant.voice.wakeword import FrameProcessor, WakeConfig, models_ready  # noqa: E402


_RIR = room()


def echo_frame(played: np.ndarray, k: int, delay_ms: int, gain: float = 0.6) -> np.ndarray:
    """Echo heard in microphone frame ``k``: the same path as :func:`echo_of`, one frame at a time."""
    start = k * FR - delay_ms * 16
    lo = start - (len(_RIR) - 1)
    src = np.zeros(FR + len(_RIR) - 1)
    a, b = max(lo, 0), max(min(start + FR, len(played)), 0)
    if b > a:
        src[a - lo:b - lo] = played[a:b]
    e = np.convolve(src, _RIR, mode="valid") * gain
    return 9000 * np.tanh(e / 9000)


def drive(proc: FrameProcessor, ref: np.ndarray, near: np.ndarray | None, near_at_s: float,
          delay_ms: int) -> list[tuple[float, tuple]]:
    """Play ``ref`` through the processor while the 'microphone' hears its echo (+ the user)."""
    proc.play(1, ref.astype(np.int16).tobytes(), 16000)
    n = len(ref) + 3 * 16000
    played = np.zeros(n)
    events: list[tuple[float, tuple]] = []
    rng = np.random.default_rng(5)
    near_full = np.zeros(n)
    if near is not None:
        s = int(near_at_s * 16000)
        near_full[s:s + len(near)] = near
    for k in range(n // FR):
        # the mic frame k hears what was written in earlier steps (echo_of adds the delay)
        mic = echo_frame(played, k, delay_ms) + near_full[k * FR:(k + 1) * FR]
        mic += rng.standard_normal(FR) * 15
        for ev in proc.step(mic.clip(-32768, 32767).astype(np.int16).tobytes(), k * 0.08):
            events.append((round(k * 0.08, 2), ev))
        if proc.out_chunk is not None:
            played[(k + 1) * FR:(k + 2) * FR] = proc.out_chunk  # written after the step
    return events


needs_models = pytest.mark.skipif(not models_ready(), reason="VAD model not downloaded")


@needs_aec
@needs_models
class TestFrameProcessorBargeIn:
    def make(self, mode: str = "auto") -> FrameProcessor:
        return FrameProcessor(WakeConfig(engines=(), barge_in=mode))

    def test_own_voice_does_not_interrupt(self) -> None:
        proc = self.make()
        events = drive(proc, far_signal(4), None, 0, delay_ms=250)
        kinds = [e[0] for _, e in events]
        assert "barge_in" not in kinds and ("play_done", 1, True) in [e for _, e in events]

    @pytest.mark.parametrize("delay_ms", [250, 750])
    def test_user_interrupts_and_is_captured_from_the_start(self, delay_ms) -> None:
        proc = self.make()
        near = load("not_wake_ru.wav") * 0.5
        events = drive(proc, far_signal(5), near, near_at_s=4.0, delay_ms=delay_ms)
        t_barge = next(t for t, e in events if e[0] == "barge_in")
        assert 4.0 < t_barge < 5.2  # about a second after the user starts
        assert (t_barge, ("play_done", 1, False)) in events  # playback cut at once
        assert any(e[0] == "capture" and e[1] == "barge" for _, e in events)
        utt = next(e for _, e in events if e[0] == "utterance")
        assert utt[2] == "barge" and len(utt[1]) / 2 / 16000 >= len(near) / 16000 * 0.8

    @pytest.mark.parametrize("delay_ms", [150, 400, 750, 1000])
    def test_no_false_barge_in_at_any_delay(self, delay_ms) -> None:
        events = drive(self.make(), far_signal(5), None, 0, delay_ms=delay_ms)
        assert "barge_in" not in [e[0] for _, e in events]

    def test_long_echo_delay_is_found(self) -> None:
        proc = self.make()
        events = drive(proc, far_signal(5), None, 0, delay_ms=750)
        delays = [e[1] for _, e in events if e[0] == "echo_delay"]
        assert delays and 0 <= delays[0] - 750 <= 85  # + one frame of timeline offset
        assert "barge_in" not in [e[0] for _, e in events]

    def test_without_echo_cancellation_own_voice_would_interrupt(self) -> None:
        proc = self.make("headphones")  # wrong mode for speakers: shows why AEC is needed
        events = drive(proc, far_signal(4), None, 0, delay_ms=250)
        assert "barge_in" in [e[0] for _, e in events]

    def test_wake_mode_never_barges_in(self) -> None:
        proc = self.make("wake")
        near = load("not_wake_ru.wav") * 0.5
        events = drive(proc, far_signal(4), near, near_at_s=3.0, delay_ms=250)
        assert "barge_in" not in [e[0] for _, e in events]


# --- playback through the listener: player, channel, hands-free --------------------------------


class AckListener:
    """Fake listener child: acknowledges playback after ``seconds``."""

    plays_audio = True

    def __init__(self, seconds: float = 0.05) -> None:
        self.on_event = None
        self.seconds = seconds
        self.played: list[tuple[int, int, int]] = []
        self.stopped = 0
        self.player = None
        self.cfg = SimpleNamespace(wake_enabled=True)
        self._timers: list[threading.Timer] = []

    def start(self):
        self.on_event(("ready", ["vosk"]))

    def stop(self):
        for t in self._timers:
            t.cancel()

    def listen_now(self, *a, **k):
        pass

    def play(self, play_id, pcm, rate):
        self.played.append((play_id, len(pcm), rate))
        t = threading.Timer(self.seconds, lambda: self.on_event(("play_done", play_id, True)))
        self._timers.append(t)
        t.start()

    def stop_play(self):
        self.stopped += 1
        for t in self._timers:
            t.cancel()


def wav_bytes(seconds: float = 0.2, rate: int = 22050) -> bytes:
    import io

    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(bytes(int(seconds * rate) * 2))
    return buf.getvalue()


class TestListenerPlayer:
    def test_queue_and_wait(self) -> None:
        from assistant.voice.player import ListenerPlayer

        lis = AckListener()
        player = ListenerPlayer(lis)
        lis.on_event = player.on_event
        player.enqueue(wav_bytes())
        player.enqueue(wav_bytes())
        assert player.is_playing and player.wait() is True and not player.is_playing
        assert [p[0] for p in lis.played] == [1, 2] and lis.played[0][2] == 22050

    def test_stop_and_interrupted_playback(self) -> None:
        from assistant.voice.player import ListenerPlayer

        lis = AckListener(seconds=5)
        player = ListenerPlayer(lis)
        lis.on_event = player.on_event
        player.enqueue(wav_bytes())
        threading.Timer(0.1, lambda: player.on_event(("play_done", 1, False))).start()
        assert player.wait() is False  # cut by a barge-in in the child
        player.enqueue(wav_bytes())
        threading.Timer(0.1, player.stop).start()
        assert player.wait() is False and lis.stopped == 1


def test_channel_synthesizes_ahead_while_playing() -> None:
    from assistant.voice.channel import VoiceChannel
    from assistant.voice.player import ListenerPlayer

    synth_times: list[float] = []

    class TTS:
        def synthesize(self, text, **kw):
            synth_times.append(time.monotonic())
            return SimpleNamespace(success=True, duration=0.3, audio_data=wav_bytes(), error=None)

    lis = AckListener(seconds=0.3)
    ch = VoiceChannel(stt=SimpleNamespace(), tts=TTS())
    player = ListenerPlayer(lis)
    lis.on_event = player.on_event
    ch.set_player(player)
    t0 = time.monotonic()
    sentence = "Это довольно длинное предложение, чтобы синтез разбил ответ на несколько частей подряд " * 3
    res = ch.speak(f"{sentence.strip()}. {sentence.strip()}. {sentence.strip()}.")
    assert res.success and res.error is None and len(lis.played) == 3
    assert synth_times[-1] - t0 < 0.2  # all synthesized up front, not after each playback


def test_hands_free_routes_playback_and_stops_on_barge_in() -> None:
    from assistant.voice.hands_free import HandsFreeLoop
    from assistant.voice.player import ListenerPlayer

    lis = AckListener(seconds=10)  # a long answer
    old_player = object()
    spoken = threading.Event()

    class Channel:
        stt = SimpleNamespace(transcribe=lambda wav, **k: SimpleNamespace(text="расскажи погоду", error=""))
        is_speaking = False
        stops = 0

        def __init__(self):
            self._player = old_player

        def set_player(self, p):
            old, self._player = self._player, p
            return old

        def speak(self, text, block=True):
            self.is_speaking = True
            spoken.set()
            ok = self._player.play(wav_bytes(), block=True)
            self.is_speaking = False
            return SimpleNamespace(success=True, error=None if ok else "interrupted")

        def stop_speaking(self):
            self.stops += 1
            self._player.stop()

    ch = Channel()
    agent = SimpleNamespace(process_message=lambda t: SimpleNamespace(response="Сейчас плюс три."), cancel=lambda: None)
    states = []
    loop = HandsFreeLoop(agent, ch, lis, cues=False, on_state=lambda s, d: states.append((s, d)))
    loop.start()
    assert isinstance(ch._player, ListenerPlayer)
    lis.on_event(("utterance", b"\x00\x00", "wake"))
    assert spoken.wait(5)
    time.sleep(0.1)
    lis.on_event(("barge_in",))
    end = time.time() + 5
    while ch.is_speaking and time.time() < end:
        time.sleep(0.01)
    assert ch.stops >= 1 and lis.stopped >= 1 and ("recording", "перебили") in states
    loop.stop()
    assert ch._player is old_player  # restored
