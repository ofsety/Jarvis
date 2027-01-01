"""Wake word state machine, end-of-speech detection and the hands-free loop.

The core is tested with scripted scores; one test runs the real
openWakeWord + Silero VAD models (offline) over a recorded fixture
"Hey Jarvis! ... Сколько сейчас времени?".
"""
from __future__ import annotations

import json
import threading
import time
import wave
from pathlib import Path
from types import SimpleNamespace

import pytest

from assistant.voice import hands_free as hf_module
from assistant.voice.hands_free import HandsFreeLoop, is_stop_phrase, parse_yes_no
from assistant.voice.wakeword import (
    FRAME,
    FRAME_MS,
    ListenerCore,
    WakeConfig,
    keyword_hit,
    models_ready,
    strip_wake_words,
    vosk_ready,
)

FIXTURES = Path(__file__).parent.parent / "fixtures"


@pytest.fixture(autouse=True)
def _silent_cues(monkeypatch):
    """No beeps from the test run."""
    played: list[str] = []
    monkeypatch.setattr(hf_module, "play_cue", lambda name: played.append(name))
    return played

FIXTURE = Path(__file__).parent.parent / "fixtures" / "hey_jarvis_ru.wav"
F = b"\x00\x00" * FRAME


def run(core: ListenerCore, script: list[tuple[float, float]], t0: float = 100.0) -> list[tuple]:
    """script: (wake_score, speech_prob) per 80 ms frame."""
    events: list[tuple] = []
    for i, (wake, speech) in enumerate(script):
        events.extend(core.process(F, wake, speech, t0 + i * FRAME_MS / 1000))
    return events


def kinds(events):
    return [e[0] for e in events]


class TestListenerCore:
    def test_wake_then_phrase_then_end(self) -> None:
        cfg = WakeConfig(end_silence_ms=400, min_speech_ms=160)
        core = ListenerCore(cfg)
        script = [(0.0, 0.0)] * 5 + [(0.9, 0.0)] + [(0.0, 0.0)] * 4 + [(0.0, 0.9)] * 10 + [(0.0, 0.0)] * 6
        ev = run(core, script)
        assert kinds(ev)[:2] == ["wake", "capture"]
        assert "speech_start" in kinds(ev) and "utterance" in kinds(ev)
        utt = next(e for e in ev if e[0] == "utterance")
        assert utt[2] == "wake"
        # pre-roll (3 waiting frames) + 10 speech + 5 silence frames until the end decision
        assert len(utt[1]) // len(F) == 3 + 10 + 5
        assert core.state == "armed"

    def test_no_speech_after_wake_times_out(self) -> None:
        core = ListenerCore(WakeConfig(start_timeout_s=0.8))
        ev = run(core, [(0.9, 0.0)] + [(0.0, 0.0)] * 13)
        assert "no_speech" in kinds(ev) and core.state == "armed"

    def test_below_threshold_ignored(self) -> None:
        core = ListenerCore(WakeConfig(threshold=0.5))
        assert run(core, [(0.49, 0.9)] * 20) == []

    def test_refractory_period(self) -> None:
        core = ListenerCore(WakeConfig(refractory_s=5.0, start_timeout_s=0.16))
        ev = run(core, [(0.9, 0.0), (0.0, 0.0), (0.0, 0.0), (0.9, 0.0)])
        assert kinds(ev).count("wake") == 1

    def test_continuation_without_wake_word(self) -> None:
        core = ListenerCore(WakeConfig(end_silence_ms=240))
        ev = core.listen_now(3.0)
        ev += run(core, [(0.0, 0.9)] * 4 + [(0.0, 0.0)] * 4)
        assert kinds(ev)[0] == "capture" and ev[0][1] == "continuation"
        assert any(e[0] == "utterance" and e[2] == "continuation" for e in ev)

    def test_max_phrase_length(self) -> None:
        core = ListenerCore(WakeConfig(max_phrase_s=1.0))
        core.listen_now(2.0)
        ev = run(core, [(0.0, 0.9)] * 40)
        assert kinds(ev).count("utterance") == 1

    def test_wake_phrase_tail_is_skipped(self) -> None:
        core = ListenerCore(WakeConfig(end_silence_ms=240, wake_tail_ms=640))
        # wake fires mid-phrase, 3 more frames of the phrase, a pause, then the request
        script = [(0.9, 0.9)] + [(0.0, 0.9)] * 3 + [(0.0, 0.0)] + [(0.0, 0.9)] * 5 + [(0.0, 0.0)] * 4
        ev = run(core, script)
        utt = next(e for e in ev if e[0] == "utterance")
        assert len(utt[1]) // len(F) == 5 + 3  # request + end silence, no wake-phrase tail

    def test_pause(self) -> None:
        core = ListenerCore(WakeConfig())
        core.paused = True
        assert run(core, [(0.9, 0.9)] * 5) == []


@pytest.mark.skipif(not models_ready(), reason="openWakeWord models not downloaded")
def test_real_models_on_fixture() -> None:
    import numpy as np
    from openwakeword.model import Model
    from openwakeword.vad import VAD

    with wave.open(str(FIXTURE)) as w:
        audio = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
    model = Model(wakeword_models=["hey_jarvis"], inference_framework="onnx")
    vad = VAD()
    core = ListenerCore(WakeConfig())
    events = []
    for i in range(0, len(audio) - FRAME, FRAME):
        frame = audio[i:i + FRAME]
        score = float(model.predict(frame)["hey_jarvis"]) if core.state == "armed" else 0.0
        prob = float(vad.predict(frame, frame_size=640)) if core.state == "capture" else 0.0
        new = core.process(frame.tobytes(), score, prob, i / 16000)
        if any(e[0] == "wake" for e in new):
            model.reset()  # as the listener child does
            vad.reset_states()
        events.extend(new)
    assert kinds(events).count("wake") == 1
    utt = next(e for e in events if e[0] == "utterance")
    seconds = len(utt[1]) / 2 / 16000
    assert 1.0 < seconds < 4.0  # the Russian question, not the wake phrase or the trailing silence


@pytest.mark.parametrize(("text", "stop"), [
    ("Стоп", True), ("стоп!", True), ("Jarvis, хватит", True), ("отмена", True), ("Stop.", True),
    ("Стоп-кран это что такое и как работает", False), ("сколько времени", False), ("", False),
])
def test_stop_phrases(text, stop) -> None:
    assert is_stop_phrase(text) is stop


# --- hands-free loop -------------------------------------------------------------


class FakeListener:
    def __init__(self) -> None:
        self.on_event = None
        self.started = False
        self.listen_calls: list[float] = []

    def start(self):
        self.started = True
        self.on_event(("ready",))

    def stop(self):
        self.started = False

    def listen_now(self, seconds, source="continuation"):
        self.listen_calls.append(seconds)


class FakeChannel:
    def __init__(self, texts):
        self.texts = list(texts)
        self.spoken: list[str] = []
        self.is_speaking = False
        self.stopped = 0
        self.stt = SimpleNamespace(transcribe=self._stt)
        self.block = threading.Event()
        self.block.set()

    def _stt(self, wav, **kw):
        assert wav[:4] == b"RIFF"
        return SimpleNamespace(text=self.texts.pop(0), error="")

    def speak(self, text, block=True):
        self.is_speaking = True
        self.spoken.append(text)
        self.block.wait(5)
        self.is_speaking = False
        return SimpleNamespace(success=True, error="interrupted" if self.stopped else None)

    def stop_speaking(self):
        self.stopped += 1
        self.block.set()


class FakeAgent:
    def __init__(self):
        self.messages: list[str] = []
        self.cancelled = 0

    def process_message(self, text):
        self.messages.append(text)
        return SimpleNamespace(response=f"ответ на «{text}»")

    def cancel(self):
        self.cancelled += 1


def wait(cond, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.01)
    return False


class TestHandsFree:
    def test_full_turn_and_continuation(self) -> None:
        listener, channel, agent = FakeListener(), FakeChannel(["который час"]), FakeAgent()
        states, exchanges = [], []
        loop = HandsFreeLoop(agent, channel, listener, continuation_s=7,
                             on_state=lambda s, d: states.append(s), on_exchange=lambda r, t: exchanges.append(r))
        loop.start()
        assert states[-1] == "armed"
        listener.on_event(("wake", 0.9))
        listener.on_event(("utterance", b"\x00\x00" * 1600, "wake"))
        assert wait(lambda: listener.listen_calls == [7])
        assert agent.messages == ["который час"]
        assert channel.spoken == ["ответ на «который час»"]
        assert exchanges == ["user", "assistant"]
        assert {"transcribing", "thinking", "speaking", "continuation"} <= set(states)
        loop.stop()
        assert states[-1] == "off"

    def test_stop_phrase_cancels_instead_of_asking(self) -> None:
        listener, channel, agent = FakeListener(), FakeChannel(["стоп"]), FakeAgent()
        loop = HandsFreeLoop(agent, channel, listener)
        loop.start()
        listener.on_event(("utterance", b"\x00\x00", "wake"))
        assert wait(lambda: agent.cancelled == 1)
        assert agent.messages == [] and channel.stopped == 1
        loop.stop()

    def test_barge_in_stops_playback(self) -> None:
        listener, channel, agent = FakeListener(), FakeChannel(["расскажи длинную историю"]), FakeAgent()
        channel.block.clear()  # playback "runs" until stopped
        loop = HandsFreeLoop(agent, channel, listener)
        loop.start()
        listener.on_event(("utterance", b"\x00\x00", "wake"))
        assert wait(lambda: channel.is_speaking)
        listener.on_event(("wake", 0.95))  # user says "Hey Jarvis" over the answer
        assert wait(lambda: not channel.is_speaking)
        assert channel.stopped == 1
        assert listener.listen_calls == []  # no continuation after an interrupted answer
        loop.stop()

    def test_empty_transcript_rearms(self) -> None:
        listener, channel, agent = FakeListener(), FakeChannel([""]), FakeAgent()
        states = []
        loop = HandsFreeLoop(agent, channel, listener, on_state=lambda s, d: states.append(s))
        loop.start()
        listener.on_event(("utterance", b"\x00\x00", "wake"))
        assert wait(lambda: states[-1] == "armed" and "transcribing" in states)
        assert agent.messages == []
        loop.stop()

    def test_listener_error_reported(self) -> None:
        listener, channel, agent = FakeListener(), FakeChannel([]), FakeAgent()
        states = []
        loop = HandsFreeLoop(agent, channel, listener, on_state=lambda s, d: states.append((s, d)))
        loop.start()
        listener.on_event(("error", "OSError: no microphone"))
        assert states[-1] == ("error", "OSError: no microphone")
        loop.stop()


# --- «Джарвис»: keyword wake (vosk) --------------------------------------------

S = b"\x01\x00" * FRAME  # a "speech" frame, distinguishable from silence


def run_kw(core: ListenerCore, script: list[tuple[float, bool]], t0: float = 100.0) -> list[tuple]:
    """script: (speech_prob, keyword hit) per frame."""
    events: list[tuple] = []
    for i, (speech, kw) in enumerate(script):
        frame = S if speech >= 0.5 else F
        events.extend(core.process(frame, 0.0, speech, t0 + i * FRAME_MS / 1000, keyword=kw))
    return events


class TestKeywordWake:
    def test_segment_with_wake_word_becomes_the_phrase(self) -> None:
        core = ListenerCore(WakeConfig(end_silence_ms=240))
        # 5 silent frames, «Джарвис, сколько» (6 frames, hit on the 6th), «времени» (4), silence
        script = [(0.0, False)] * 5 + [(0.9, False)] * 5 + [(0.9, True)] + [(0.9, False)] * 4 + [(0.0, False)] * 3
        ev = run_kw(core, script)
        assert kinds(ev)[:2] == ["wake", "capture"] and ev[1][1] == "wake_kw"
        utt = next(e for e in ev if e[0] == "utterance")
        assert utt[2] == "wake_kw"
        frames = [utt[1][i:i + len(F)] for i in range(0, len(utt[1]), len(F))]
        # 5 pre-roll frames + the whole phrase (6 + 4 speech) + 3 frames of end silence
        assert len(frames) == 5 + 10 + 3
        assert frames[5:15] == [S] * 10 and frames[:5] == [F] * 5
        assert core.state == "armed"

    def test_old_segment_is_forgotten_after_a_pause(self) -> None:
        core = ListenerCore(WakeConfig(end_silence_ms=240, segment_silence_ms=400, pre_roll_ms=160))
        script = ([(0.9, False)] * 10 + [(0.0, False)] * 6  # earlier talk, then a long pause
                  + [(0.9, True)] + [(0.9, False)] * 2 + [(0.0, False)] * 3)
        utt = next(e for e in run_kw(core, script) if e[0] == "utterance")
        assert len(utt[1]) // len(F) == 2 + 3 + 3  # pre-roll + new phrase + end silence

    def test_wake_disabled_ignores_both_engines_but_hotkey_listens(self) -> None:
        core = ListenerCore(WakeConfig(wake_enabled=False, end_silence_ms=240))
        assert run_kw(core, [(0.9, True)] * 5) == []
        assert run(core, [(0.99, 0.9)] * 5) == []
        ev = core.listen_now(3.0, "hotkey")
        ev += run(core, [(0.0, 0.9)] * 4 + [(0.0, 0.0)] * 4)
        assert any(e[0] == "utterance" and e[2] == "hotkey" for e in ev)


@pytest.mark.parametrize(("words", "hit"), [
    (["джарвис"], True), (["эй", "джарвис", "привет"], True), (["джарвиса"], True), (["джарвису"], True),
    (["пожарный"], False), (["жарвис"], False), (["джарвисами"], False), ([], False),
])
def test_keyword_hit(words, hit) -> None:
    assert keyword_hit(words, ("джарвис",)) is hit


@pytest.mark.parametrize(("text", "clean"), [
    ("Джарвис, сколько времени?", "сколько времени?"),
    ("Эй, Джарвис! Открой браузер", "Открой браузер"),
    ("Hey Jarvis, привет", "привет"),
    ("джарвиса", ""),
    ("Скажи Джарвису привет", "Скажи Джарвису привет"),  # only a leading wake word is removed
    ("сколько времени", "сколько времени"),
])
def test_strip_wake_words(text, clean) -> None:
    assert strip_wake_words(text, ("джарвис",)) == clean


@pytest.mark.parametrize(("text", "verdict"), [
    ("Да, отправляй", True), ("Конечно", True), ("окей", True), ("да, не вопрос", True),
    ("Нет", False), ("не надо", False), ("Отмена!", False), ("да нет, не надо", False),
    ("может быть", None), ("", None),
])
def test_parse_yes_no(text, verdict) -> None:
    assert parse_yes_no(text) is verdict


def _read_wav(name: str) -> bytes:
    with wave.open(str(FIXTURES / name)) as w:
        assert w.getframerate() == 16000 and w.getnchannels() == 1
        return w.readframes(w.getnframes())


def _feed(proc, pcm: bytes) -> list[tuple]:
    pcm += b"\x00\x00" * 16000 * 2  # 2 s of trailing silence ends the phrase
    events: list[tuple] = []
    for i in range(0, len(pcm) - 2 * FRAME + 1, 2 * FRAME):
        events.extend(proc.step(pcm[i:i + 2 * FRAME], i / 2 / 16000))
    return events


@pytest.mark.skipif(not (vosk_ready() and models_ready()), reason="vosk / VAD models not downloaded")
class TestVoskOnRecordings:
    """The real FrameProcessor (vosk + Silero VAD) on synthetic Russian speech."""

    @pytest.fixture
    def proc_factory(self):
        from assistant.voice.wakeword import FrameProcessor

        return lambda: FrameProcessor(WakeConfig(engines=("vosk",)))

    def test_dzharvis_wakes_and_keeps_the_request(self, proc_factory) -> None:
        proc = proc_factory()
        assert proc.active_engines == ["vosk"]
        events = _feed(proc, _read_wav("dzharvis_ru.wav"))  # «Джарвис, сколько времени?»
        assert kinds(events).count("wake") == 1
        utt = next(e for e in events if e[0] == "utterance")
        assert utt[2] == "wake_kw"
        seconds = len(utt[1]) / 2 / 16000
        assert seconds > 1.2  # the wake word and the question, not just a fragment

    def test_similar_word_does_not_wake(self, proc_factory) -> None:
        events = _feed(proc_factory(), _read_wav("not_wake_ru.wav"))  # «Пожарный приехал быстро»
        assert "wake" not in kinds(events)


# --- hands-free: hotkey activation, «Джарвис» alone, voice confirmation ---------------


class SlowListener(FakeListener):
    """The microphone child takes a while: no "ready" on start."""

    def start(self):
        self.started = True


class ConfirmingAgent(FakeAgent):
    """Asks for confirmation inside its turn, as a HIGH tool would."""

    def __init__(self):
        super().__init__()
        self.loop = None
        self.answers: list = []

    def process_message(self, text):
        self.messages.append(text)
        self.answers.append(self.loop.confirm("Отправить маме «привет»?", timeout_s=3.0))
        return SimpleNamespace(response="готово" if self.answers[-1] else "не отправляю")


def confirming_loop(texts):
    listener, channel, agent = FakeListener(), FakeChannel(texts), ConfirmingAgent()
    states = []
    loop = HandsFreeLoop(agent, channel, listener, cues=False, on_state=lambda s, d: states.append(s))
    agent.loop = loop
    loop.start()
    listener.on_event(("utterance", b"\x00\x00", "wake"))
    return loop, listener, channel, agent, states


class TestHandsFreeActivation:
    def test_hotkey_before_microphone_is_ready_is_queued(self, _silent_cues) -> None:
        listener = SlowListener()
        states = []
        loop = HandsFreeLoop(FakeAgent(), FakeChannel([]), listener, on_state=lambda s, d: states.append(s))
        loop.activate("hotkey")
        assert listener.started and listener.listen_calls == []
        listener.on_event(("ready", ["vosk", "openwakeword"]))
        assert listener.listen_calls == [4.0]
        assert loop.engines == ["vosk", "openwakeword"]
        assert states[-1] == "recording" and _silent_cues == ["listen"]
        loop.stop()

    def test_hotkey_interrupts_speech(self) -> None:
        listener, channel = FakeListener(), FakeChannel([])
        loop = HandsFreeLoop(FakeAgent(), channel, listener, cues=False)
        loop.start()
        channel.is_speaking = True
        loop.activate()
        assert channel.stopped == 1 and listener.listen_calls == [4.0]
        loop.stop()

    def test_wake_disabled_means_hotkey_only_state(self) -> None:
        listener = FakeListener()
        listener.cfg = WakeConfig()
        listener.set_wake_enabled = lambda on: setattr(listener.cfg, "wake_enabled", on)
        states = []
        loop = HandsFreeLoop(FakeAgent(), FakeChannel([]), listener, cues=False,
                             on_state=lambda s, d: states.append(s))
        loop.start()
        loop.set_wake_enabled(False)
        assert states[-1] == "hotkey_only"
        loop.set_wake_enabled(True)
        assert states[-1] == "armed"
        loop.stop()

    def test_only_the_wake_word_waits_for_the_request(self) -> None:
        listener, channel, agent = FakeListener(), FakeChannel(["Джарвис."]), FakeAgent()
        loop = HandsFreeLoop(agent, channel, listener, cues=False, wake_phrases=("джарвис",))
        loop.start()
        listener.on_event(("utterance", b"\x00\x00", "wake_kw"))
        assert wait(lambda: listener.listen_calls == [4.0])
        assert agent.messages == []
        loop.stop()

    def test_wake_word_is_removed_from_the_request(self) -> None:
        listener, channel, agent = FakeListener(), FakeChannel(["Джарвис, сколько времени?"]), FakeAgent()
        loop = HandsFreeLoop(agent, channel, listener, cues=False, wake_phrases=("джарвис",))
        loop.start()
        listener.on_event(("utterance", b"\x00\x00", "wake_kw"))
        assert wait(lambda: agent.messages == ["сколько времени?"])
        loop.stop()


class TestVoiceConfirmation:
    def test_yes(self) -> None:
        loop, listener, channel, agent, states = confirming_loop(["напиши маме привет", "Да, отправляй"])
        assert wait(lambda: 3.0 in listener.listen_calls)  # asked and listening for the answer
        assert channel.spoken == ["Отправить маме «привет»?"] and "confirming" in states
        listener.on_event(("wake", 1.0))  # «Джарвис» inside the answer is not a new request
        listener.on_event(("utterance", b"\x00\x00", "confirm"))
        assert wait(lambda: agent.answers == [True])
        assert wait(lambda: channel.spoken[-1] == "готово")
        loop.stop()

    def test_no(self) -> None:
        loop, listener, channel, agent, _ = confirming_loop(["напиши маме привет", "нет, не надо"])
        assert wait(lambda: 3.0 in listener.listen_calls)
        listener.on_event(("utterance", b"\x00\x00", "confirm"))
        assert wait(lambda: agent.answers == [False])
        loop.stop()

    def test_unclear_answer_asks_once_more(self) -> None:
        loop, listener, channel, agent, _ = confirming_loop(["напиши маме привет", "может быть", "да"])
        assert wait(lambda: listener.listen_calls.count(3.0) == 1)
        listener.on_event(("utterance", b"\x00\x00", "confirm"))
        assert wait(lambda: listener.listen_calls.count(3.0) == 2)
        assert channel.spoken[1] == "Не расслышал: да или нет?"
        listener.on_event(("utterance", b"\x00\x00", "confirm"))
        assert wait(lambda: agent.answers == [True])
        loop.stop()

    def test_silence_is_no_answer(self) -> None:
        loop, listener, channel, agent, _ = confirming_loop(["напиши маме привет"])
        assert wait(lambda: 3.0 in listener.listen_calls)
        listener.on_event(("no_speech", "confirm"))
        assert wait(lambda: agent.answers == [None])
        loop.stop()

    def test_outside_a_voice_turn_returns_none(self) -> None:
        loop = HandsFreeLoop(FakeAgent(), FakeChannel([]), FakeListener(), cues=False)
        loop.start()
        assert loop.in_turn() is False
        assert loop.confirm("Удалить?") is None
        loop.stop()


@pytest.mark.skipif(not (vosk_ready() and models_ready()), reason="vosk / VAD models not downloaded")
class TestGivesUp:
    """Called by the user, then silence or sound without words: he stops after 4 s by himself."""

    def run(self, said: str, *, live_text: bool = False, source: str = "hotkey", seconds: float = 6) -> tuple[list[tuple], float]:
        from types import SimpleNamespace

        from assistant.voice.wakeword import FrameProcessor

        proc = FrameProcessor(WakeConfig(engines=("vosk",), live_text=live_text))
        proc.vad = SimpleNamespace(predict=lambda *a, **k: 0.0 if said is None else 0.9, reset_states=lambda: None)
        proc.draft.rec = SimpleNamespace(AcceptWaveform=lambda d: False, Reset=lambda: None,
                                         PartialResult=lambda: json.dumps({"partial": said or ""}))
        proc.core.listen_now(4, source, None, 30)
        events: list[tuple] = []
        for i in range(int(seconds / 0.08)):
            new = proc.step(b"\0" * 2 * FRAME, i * 0.08)
            events += new
            if any(e[0] == "armed" for e in new):
                return events, (i + 1) * 0.08
        return events, seconds

    def test_silence(self) -> None:
        events, after = self.run(None)
        assert ("no_speech", "hotkey") in events and after == pytest.approx(4, abs=0.1)

    @pytest.mark.parametrize("said", ["", "а", "джарвис"])
    @pytest.mark.parametrize("live_text", [True, False])
    def test_sound_without_words(self, said, live_text) -> None:
        events, after = self.run(said, live_text=live_text)
        assert ("no_speech", "hotkey", "unclear") in events and after == pytest.approx(4, abs=0.1)
        assert "utterance" not in kinds(events)

    def test_clear_words_are_not_cut(self) -> None:
        events, _ = self.run("открой браузер")
        assert "no_speech" not in kinds(events) and "words" not in kinds(events)

    def test_yes_no_and_editing_wait_as_before(self) -> None:
        for source in ("confirm", "voice_note", "edit", "ptt"):
            assert "no_speech" not in kinds(self.run("", source=source)[0])
