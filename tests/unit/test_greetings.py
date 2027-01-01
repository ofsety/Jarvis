"""Greetings at the call, «сэр», and the manner an interface style brings."""
from __future__ import annotations

import itertools
import re
import threading
import time
import tomllib
from datetime import datetime
from types import SimpleNamespace

import pytest

from assistant.agent.style import ADDRESS, TONES, ReplyStyle
from assistant.i18n import catalog
from assistant.voice import greetings as g
from assistant.voice.base import TTSResult
from assistant.voice.config import AudioConfig
from assistant.voice.greetings import Greeter, Greetings, Manner, parts_for
from assistant.voice.hands_free import HandsFreeLoop
from assistant.voice.routing import FallbackTTS
from assistant.voice.wav import pcm_to_wav, wav_duration
from tests.unit.test_style import app  # noqa: F401 - fixture

WAV = pcm_to_wav(b"\1\1" * 2400, AudioConfig(sample_rate=24000, channels=1))  # 0.1 s
EVENING = datetime(2027, 1, 1, 20)


def make(tmp_path, manner=None, options=None, record=None):
    asked: list[str] = []

    def synthesize(text, voice, lang):
        asked.append(text)
        return WAV

    state = SimpleNamespace(manner=manner or Manner(voice="v"), options=options or Greetings(), asked=asked)
    state.greeter = Greeter(record or synthesize, lambda: state.manner, lambda: state.options, tmp_path / "g")
    return state


def wait_warm(greeter: Greeter) -> None:
    greeter.refresh()
    end = time.monotonic() + 5
    while greeter._worker is not None and time.monotonic() < end:
        time.sleep(0.01)
    assert greeter._worker is None


class TestParts:
    def test_every_manner_and_style_has_combinations(self) -> None:
        for tone, address, style in itertools.product(TONES, ADDRESS, ("pixel", "classic", "ice")):
            own = ("Лёд крепкий.",) if style == "ice" else ()
            parts = parts_for(Manner(tone, address, style=style, style_phrases=own), "day")
            assert len(parts.hails) * len(parts.seconds) >= 8 and len(parts.shorts) >= 3
            assert own == () or own[0] in parts.seconds
            said = " ".join(parts.all())
            assert "{0}" not in said and "сэр" not in said
            wrong = r"\b(вас|вам|вашим|здравствуйте)\b" if address == "ty" else r"\b(тебя|твоим|здравствуй)\b"
            assert not re.search(wrong, said, re.I)

    def test_styles_and_tones_differ(self) -> None:
        assert len({parts_for(Manner(t, "ty"), "day").shorts for t in TONES}) == len(TONES)
        assert parts_for(Manner(style="pixel")).seconds != parts_for(Manner(style="classic")).seconds

    def test_sir_and_time_of_day(self) -> None:
        parts = parts_for(Manner("business", "vy", sir=True), "evening")
        assert "Добрый вечер, сэр." in parts.hails and not any("утро" in x for x in parts.hails)
        assert "Слушаю вас, сэр." in parts.shorts
        assert not any("ночи" in x for x in parts_for(Manner(), "night").hails)  # that is a goodbye

    def test_everything_is_translated(self) -> None:
        words = {t for m in g.MANNER.values() for group in m for t in group}
        words |= {t for s in g.STYLE_PHRASES.values() for t in s} | {g.MORNING, g.DAY, g.EVENING, ", сэр"}
        assert words <= set(catalog("es"))


class TestGreeter:
    def test_full_first_then_short_without_repeating(self, tmp_path) -> None:
        s = make(tmp_path)
        wait_warm(s.greeter)
        words, wav = s.greeter.greet(EVENING)
        assert len(re.findall(r"[.!?]", words)) == 2 and wav_duration(wav) == pytest.approx(0.32, abs=0.01)
        said = [s.greeter.greet(EVENING)[0] for _ in range(12)]
        assert all(x in parts_for(s.manner).shorts for x in said)
        assert all(a != b for a, b in zip(said, said[1:], strict=False))

    def test_never_waits_for_a_recording(self, tmp_path) -> None:
        gate = threading.Event()
        s = make(tmp_path, record=lambda *a: gate.wait(5) and WAV)
        started = time.monotonic()
        assert s.greeter.greet(EVENING) is None and time.monotonic() - started < 0.5
        gate.set()
        wait_warm(s.greeter)
        assert s.greeter.greet(EVENING)

    def test_recorded_once_for_each_voice(self, tmp_path) -> None:
        s = make(tmp_path)
        wait_warm(s.greeter)
        n = len(s.asked)
        again = make(tmp_path)  # another start of the program
        wait_warm(again.greeter)
        assert n and not again.asked
        again.manner = Manner(voice="other")
        assert again.greeter.greet(EVENING) is None
        wait_warm(again.greeter)
        assert len(again.asked) == n

    def test_own_only_and_off(self, tmp_path) -> None:
        s = make(tmp_path, options=Greetings(builtin=False, custom=("Командир на мостике.",)))
        wait_warm(s.greeter)
        assert s.asked == ["Командир на мостике."]
        assert s.greeter.greet(EVENING)[0] == s.greeter.greet(EVENING)[0] == "Командир на мостике."
        s.options = Greetings(enabled=False, custom=("Командир на мостике.",))
        assert s.greeter.greet(EVENING) is None

    def test_own_are_heard_among_ours(self, tmp_path) -> None:
        s = make(tmp_path, options=Greetings(custom=("Свой.",)))
        wait_warm(s.greeter)
        said = [s.greeter.greet(EVENING)[0] for _ in range(80)]
        assert 10 < said.count("Свой.") < 70

    def test_a_failure_is_not_hammered(self, tmp_path) -> None:
        tries: list[str] = []
        s = make(tmp_path, record=lambda text, *a: tries.append(text))
        wait_warm(s.greeter)
        for _ in range(5):
            assert s.greeter.greet(EVENING) is None
        assert len(tries) == 1

    def test_settings_are_cleaned(self) -> None:
        o = Greetings.from_config({"custom": ["  a   b ", "", "a b"] + [f"x{i}" * 90 for i in range(30)]})
        assert o.custom[0] == "a b" and len(o.custom) == g.CUSTOM_MAX and max(map(len, o.custom)) <= g.CUSTOM_CHARS


class Channel:
    def __init__(self) -> None:
        self.played: list[bytes] = []
        self.is_speaking = False
        self._over = threading.Event()
        self.finish = True

    def play_wav(self, wav: bytes, block: bool = True) -> bool:
        self.played.append(wav)
        self.is_speaking = True
        if self.finish:
            self.is_speaking = False
            return True
        self._over.wait(5)
        self.is_speaking = False
        return False

    def stop_speaking(self) -> None:
        self._over.set()


class Listener:
    plays_audio = False

    def __init__(self) -> None:
        self.cfg = SimpleNamespace(wake_enabled=True, live_text=False)
        self.heard: list[str] = []

    def start(self) -> None:
        self.on_event(("ready", ["vosk"]))

    def stop(self) -> None: ...

    def arm(self) -> None: ...

    def listen_now(self, wait_s, source, *a) -> None:
        self.heard.append(source)


@pytest.fixture()
def loop():
    made = HandsFreeLoop(SimpleNamespace(cancel=lambda: None), Channel(), Listener(), cues=False)
    made.greet = lambda: ("Да, сэр?", WAV)
    made.start()
    yield made
    made.channel.stop_speaking()
    made.stop()


def until(check) -> None:
    end = time.monotonic() + 3
    while not check() and time.monotonic() < end:
        time.sleep(0.01)
    assert check()


class TestLoop:
    def test_greets_and_then_listens(self, loop) -> None:
        states = []
        loop.on_state = lambda s, d: states.append((s, loop.greeting))
        loop.activate()
        until(lambda: loop.listener.heard == ["hotkey"])
        assert states == [("speaking", "Да, сэр?"), ("recording", "")]

    def test_second_press_skips_the_greeting(self, loop) -> None:
        loop.channel.finish = False
        loop.activate()
        until(lambda: loop.channel.is_speaking)
        loop.activate()
        time.sleep(0.15)
        assert loop.listener.heard == ["hotkey"] and len(loop.channel.played) == 1

    def test_talking_over_it_is_the_request(self, loop) -> None:
        loop.channel.finish = False
        loop.activate()
        until(lambda: loop.channel.is_speaking)
        loop._on_event(("barge_in",))
        time.sleep(0.15)
        assert loop.state == "recording" and not loop.listener.heard  # the child is already recording

    def test_stop_during_the_greeting(self, loop) -> None:
        loop.channel.finish = False
        loop.activate()
        until(lambda: loop.channel.is_speaking)
        loop.stop_turn()
        time.sleep(0.15)
        assert loop.state == "armed" and not loop.listener.heard

    def test_only_the_name_is_greeted_a_request_is_not(self, loop) -> None:
        loop.wake_phrases = ("джарвис",)
        loop._handle(b"", "wake_kw", "Джарвис")
        until(lambda: loop.listener.heard == ["wake"])
        loop.agent.process_message = lambda text: SimpleNamespace(response="")
        loop._handle(b"", "wake_kw", "Джарвис, который час")
        assert len(loop.channel.played) == 1

    def test_without_a_greeting_he_listens_at_once(self, loop) -> None:
        loop.greet = lambda: None
        loop.activate()
        assert loop.listener.heard == ["hotkey"]


def test_recording_uses_exactly_the_chosen_voice() -> None:
    def provider(name, ok=True):
        return SimpleNamespace(name=name, pool=1, is_available=lambda: ok, asked=[],
                               synthesize=lambda text, **k: TTSResult(success=True, audio_data=name.encode()))

    windows = SimpleNamespace(name="windows", is_available=lambda: True)
    tts = FallbackTTS([provider("fish"), provider("cartesia"), windows])
    assert tts.synthesize_as("x", "fish:1", "ru") == b"fish" and tts.synthesize_as("x", "abc", "ru") == b"cartesia"
    assert FallbackTTS([provider("fish", ok=False), provider("cartesia"), windows]).synthesize_as("x", "fish:1", "ru") is None


class TestManner:
    def test_classic_is_formal_and_the_others_keep_theirs(self, app, tmp_path) -> None:  # noqa: F811
        app.use_style_voice("classic", {})
        assert (app.style.tone, app.style.address, app.style.sir) == ("business", "vy", "yes")
        assert "«сэр»: естественно" in app.session.system_prompt
        app.use_style_voice("pixel", {})
        assert (app.style.tone, app.style.address, app.style.sir) == ("friendly", "ty", "no")

    def test_a_choice_in_classic_stays_in_classic(self, app, tmp_path) -> None:  # noqa: F811
        app.use_style_voice("classic", {})
        app.set_style(ReplyStyle(length="short", tone="business", address="vy", sir="no"))
        app.use_style_voice("pixel", {})
        assert app.style.length == "short" and app.style.address == "ty"
        app.set_style(ReplyStyle(tone="casual", sir="yes"))
        app.use_style_voice("classic", {})
        assert app.style.tone == "business" and app.style.sir == "no"
        saved = tomllib.loads((tmp_path / "jarvis.toml").read_text(encoding="utf-8"))["style"]
        assert saved["tone"] == "casual" and saved["by_style"]["classic"] == {"tone": "business", "address": "vy", "sir": "no"}

    def test_greetings_are_saved(self, app, tmp_path) -> None:  # noqa: F811
        assert app.greetings.enabled
        app.set_greetings({"enabled": True, "builtin": False, "custom": ["Привет, капитан."]})
        saved = tomllib.loads((tmp_path / "jarvis.toml").read_text(encoding="utf-8"))["greetings"]
        assert saved == {"enabled": True, "builtin": False, "custom": ["Привет, капитан."]}
        assert app.greetings.custom == ("Привет, капитан.",)
