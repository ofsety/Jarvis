"""The text of a phrase while it is said, correcting it by hand, the Stop button, Fish Audio voices."""
from __future__ import annotations

import io
import json
import time
from concurrent.futures import Future
from types import SimpleNamespace

import pytest

from assistant.config.secrets import ApiKey
from assistant.llm.base import PaidEndpointBlocked, ProviderUnavailable
from assistant.llm.keypool import KeyPool
from assistant.voice import hands_free
from assistant.voice.base import TTSResult
from assistant.voice.cartesia_tts import CartesiaTTS
from assistant.voice.draft import Budget, DraftTap
from assistant.voice.fish_tts import FishTTS
from assistant.voice.routing import FallbackTTS
from assistant.voice.wakeword import FRAME, ListenerCore, WakeConfig

pytest.importorskip("PySide6")
from tests.unit.test_qt_gui import gui_app, qapp  # noqa: E402, F401 - fixtures
from tests.unit.test_web_ui import call, window  # noqa: E402, F401 - fixtures

QUIET, LOUD = b"\0\0" * FRAME, b"\1\1" * FRAME


class Words:
    """Vosk that hears one more word with every loud frame."""

    def __init__(self) -> None:
        self.n = 0

    def AcceptWaveform(self, data: bytes) -> bool:  # noqa: N802
        self.n += data.count(LOUD)
        return False

    def PartialResult(self) -> str:  # noqa: N802
        return json.dumps({"partial": " ".join(["слово"] * self.n)})

    def Reset(self) -> None:  # noqa: N802
        self.n = 0


def play(core: ListenerCore, tap: DraftTap, frames: str) -> list[tuple]:
    """'#' is speech, '.' is silence."""
    out: list[tuple] = []
    for c in frames:
        prob = 0.9 if c == "#" else 0.0
        out += _step(core, tap, LOUD if c == "#" else QUIET, prob)
    return out


def _step(core: ListenerCore, tap: DraftTap, frame: bytes, prob: float) -> list[tuple]:
    events = core.process(frame, 0.0, prob, 0.0)  # first the state machine, then its phrase
    return tap.step(core.live_phrase, prob, events)


class TestTap:
    def setup_method(self) -> None:
        self.core, self.tap = ListenerCore(WakeConfig()), DraftTap(Words(), 0.5)
        self.core.listen_now(8, "hotkey")

    def test_words_then_pause_then_ready_result(self) -> None:
        events = play(self.core, self.tap, "..####" + "." * 12)
        kinds = [e[0] for e in events]
        assert kinds.index("words") < kinds.index("pause") < kinds.index("settled") < kinds.index("utterance")
        assert kinds.count("pause") == 1

    def test_words_after_the_pause_are_a_new_part(self) -> None:
        events = play(self.core, self.tap, "####" + "." * 6 + "##" + ".")
        assert [e for e in events if e[0] == "words"][-1] == ("words", 1, "слово слово")
        assert not any(e[0] == "settled" for e in events)

    def test_faint_speech_after_the_pause_is_recognized_again(self) -> None:
        play(self.core, self.tap, "####" + "." * 7)
        _step(self.core, self.tap, QUIET, 0.3)  # below the threshold of speech, but not silence
        events = play(self.core, self.tap, "." * 4)
        assert "utterance" in [e[0] for e in events] and "settled" not in [e[0] for e in events]

    def test_answers_and_voice_messages_are_not_shown(self) -> None:
        self.core.listen_now(8, "confirm")
        assert [e[0] for e in play(self.core, self.tap, "####" + "." * 12)] == ["speech_start", "utterance", "armed"]

    def test_cut_waits_for_the_end_of_the_word(self) -> None:
        play(self.core, self.tap, "####")
        assert self.core.cut(30, "edit") == []
        assert [e[0] for e in play(self.core, self.tap, "#.")] == ["words"]
        events = play(self.core, self.tap, ".")
        assert [e[0] for e in events] == ["part", "capture"] and events[0][1].count(LOUD) == 5
        assert self.core.state == "capture"

    def test_cut_does_not_wait_forever(self) -> None:
        play(self.core, self.tap, "####")
        self.core.cut(30, "edit")
        assert "part" in [e[0] for e in play(self.core, self.tap, "#" * 20)]


def test_budget() -> None:
    now = [0.0]
    budget = Budget(2, clock=lambda: now[0])
    assert [budget.take(), budget.take(), budget.take()] == [True, True, False]
    now[0] = 61
    assert budget.take()


class Listener:
    def __init__(self) -> None:
        self.cfg = WakeConfig(live_text=True)
        self.calls: list[str] = []

    def __getattr__(self, name: str):
        if name in ("listen_now", "cut", "arm", "start", "stop"):
            return lambda *_a: self.calls.append(name)
        raise AttributeError(name)


@pytest.fixture
def loop(monkeypatch):
    monkeypatch.setattr(hands_free, "play_cue", lambda *_a: None)
    heard, asked, news = [], [], []
    stt = SimpleNamespace(transcribe=lambda *_a, **_k: (heard.append(1), SimpleNamespace(text="Привет, мир.", error=""))[1])
    channel = SimpleNamespace(stt=stt, is_speaking=False, stop_speaking=lambda: None, speak=lambda *_a, **_k: None)
    agent = SimpleNamespace(cancel=lambda: None,
                            process_message=lambda t: (asked.append(t), SimpleNamespace(response=""))[1])
    made = hands_free.HandsFreeLoop(agent, channel, Listener(), on_draft=news.append)
    made.start()
    made._on_event(("ready", ["vosk"]))
    made.heard, made.asked, made.news = heard, asked, news
    yield made
    made.stop()


def until(check, seconds: float = 3.0) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end and not check():
        time.sleep(0.01)
    return bool(check())


def say(loop) -> None:
    for ev in (("capture", "hotkey"), ("words", 0, "привет мир"), ("pause", 1, QUIET)):
        loop._on_event(ev)


class TestLoop:
    def test_phrase_is_recognized_once(self, loop) -> None:
        say(loop)
        assert {"text": "привет мир"} in loop.news
        assert until(lambda: {"text": "Привет, мир."} in loop.news)
        loop._on_event(("settled", 1))
        loop._on_event(("utterance", QUIET, "hotkey"))
        assert until(lambda: loop.asked == ["Привет, мир."]) and len(loop.heard) == 1

    def test_failed_draft_is_recognized_again(self, loop) -> None:
        bad: Future[str] = Future()
        bad.set_exception(RuntimeError("429"))
        assert loop._resolve(QUIET, bad) == "Привет, мир."

    def test_clicked_text_is_not_sent_until_the_user_says_so(self, loop) -> None:
        say(loop)
        assert loop.edit() and "cut" in loop.listener.calls
        loop._on_event(("part", QUIET))
        assert until(lambda: {"fix": "Привет, мир."} in loop.news)
        for ev in (("capture", "edit"), ("words", 0, "и ещё"), ("utterance", QUIET, "edit")):
            loop._on_event(ev)
        assert until(lambda: {"add": "Привет, мир."} in loop.news) and loop.asked == []
        loop.submit("Исправлено")
        assert until(lambda: loop.asked == ["Исправлено"]) and not loop.editing

    def test_keyboard_noise_is_not_added(self, loop) -> None:
        loop._on_event(("capture", "hotkey"))
        loop.edit()
        loop._on_event(("capture", "edit"))
        loop._on_event(("utterance", QUIET, "edit"))
        time.sleep(0.1)
        assert loop.heard == []

    def test_cancelled_text_is_gone(self, loop) -> None:
        say(loop)
        loop.edit()
        loop.discard()
        assert loop.state == "armed" and not loop.editing and loop.asked == []

    def test_stop_also_closes_the_microphone(self, loop) -> None:
        loop._on_event(("capture", "hotkey"))
        loop.stop_turn()
        assert loop.listener.calls[-1] == "arm" and loop.state == "armed"

    def test_quotes_around_a_whole_phrase_go_away(self, loop) -> None:
        loop.channel.stt.transcribe = lambda *_a, **_k: SimpleNamespace(text="«Купи хлеб».", error="")
        assert loop.transcribe(QUIET) == "Купи хлеб."
        loop.channel.stt.transcribe = lambda *_a, **_k: SimpleNamespace(text="«Война» и «Мир»", error="")
        assert loop.transcribe(QUIET) == "«Война» и «Мир»"


# --- the window -------------------------------------------------------------------------

class Running:
    running = True

    def __init__(self) -> None:
        self.log: list[str] = []

    def __getattr__(self, name: str):
        return lambda *_a: self.log.append(name) or True


def test_stop_button_stops_the_voice(window) -> None:  # noqa: F811
    window.voice.hf = loop = Running()
    call(window, "stop")
    assert loop.log == ["stop_turn"]
    window.voice.hf = None
    call(window, "stop")  # and without the voice loop it does not fail either


def test_sent_phrase_cannot_be_taken_back_after_an_action(window) -> None:  # noqa: F811
    window.voice.hf = loop = Running()
    window.ui.set_activity("recording")
    assert call(window, "draft.edit") is True
    window.ui.set_activity("thinking")
    window.api.on_event(SimpleNamespace(kind="tool_call", data={"tool": "open_app"}, message="", title="",
                                         created_at=""))
    window.ui.set_activity("confirming")  # «да или нет?» does not make it a new phrase
    window.api.on_event(SimpleNamespace(kind="tool_done", data={}, message="", title="", created_at=""))
    assert call(window, "draft.edit") is False and loop.log == ["edit"]
    window.voice.hf = None


def test_live_text_can_be_turned_off(window) -> None:  # noqa: F811
    assert call(window, "voice")["live_text"] is True
    call(window, "voice.set", "live_text", False)
    assert window.app.wake_config().live_text is False and call(window, "voice")["live_text"] is False


def test_places_of_the_overlay() -> None:
    pytest.importorskip("PySide6.QtWebEngineWidgets")
    from assistant.ui_web.overlay import ListenOverlay

    o = SimpleNamespace(_text_spot=[16, 330, 428, 60], _ball_spot=[230, 286, 35])
    assert [ListenOverlay.spot_at(o, *p) for p in ((230, 290), (30, 340), (30, 290), (230, 100))] == \
        ["ball", "text", "", ""]


# --- Fish Audio ---------------------------------------------------------------------------

def _pool(name: str) -> KeyPool:
    return KeyPool(name, [ApiKey(name, 1, f"value-{name}")])


class Stream(io.BytesIO):
    def read1(self, size: int = -1) -> bytes:
        return super().read1(5000)


class TestFish:
    def fish(self, monkeypatch, answer, **kw) -> FishTTS:
        self.sent: list[tuple] = []

        def post(url, payload, **k):
            self.sent.append((url, payload, k["headers"]))
            return answer

        monkeypatch.setattr("assistant.voice.fish_tts.open_json_stream", post)
        return FishTTS(_pool("FISH"), voices=["abc"], choice={"ru": "fish:abc"},
                       config=SimpleNamespace(language="ru"), **kw)

    def test_pieces_join_without_a_gap(self, monkeypatch) -> None:
        from assistant.voice.player import wav_to_pcm

        pcm, got = bytes(range(256)) * 200, []
        fish = self.fish(monkeypatch, Stream(pcm))
        result = fish.synthesize("Привет", on_audio=lambda wav: got.append(wav_to_pcm(wav)[0]) or True)
        assert result.success and not result.audio_data and b"".join(got) == pcm
        assert len(got) > 2 and all(len(p) % (1920 * 2) == 0 for p in got[:-1])  # whole steps of 80 ms
        url, payload, headers = self.sent[0]
        assert payload["reference_id"] == "abc" and headers["model"].endswith("-free")

    def test_stop_ends_the_download(self, monkeypatch) -> None:
        stream = Stream(bytes(200_000))
        self.fish(monkeypatch, stream).synthesize("Привет", on_audio=lambda _w: False)
        assert stream.closed

    def test_whole_clip_without_a_queue(self, monkeypatch) -> None:
        result = self.fish(monkeypatch, Stream(bytes(48_000))).synthesize("Привет")
        assert result.audio_data[:4] == b"RIFF" and result.duration == pytest.approx(1.0)

    def test_paid_model_is_never_called(self, monkeypatch) -> None:
        with pytest.raises(PaidEndpointBlocked):
            self.fish(monkeypatch, Stream(b""), model="s2.1-pro").synthesize("Привет")
        assert self.sent == []

    def test_no_sound_means_the_next_voice(self, monkeypatch) -> None:
        class Spare:
            name = "cartesia"
            is_available = staticmethod(lambda: True)
            synthesize = staticmethod(lambda _t, **_k: TTSResult(success=True, audio_data=b"x"))

        class Broken(Stream):
            def read1(self, size: int = -1) -> bytes:
                raise OSError("reset")

        router = FallbackTTS([self.fish(monkeypatch, Broken()), Spare()])
        assert router.streams and router.synthesize("Привет", on_audio=lambda _w: True).success
        assert router.last_used == "cartesia"

    def test_broken_off_phrase_is_not_said_twice(self, monkeypatch) -> None:
        class Half(Stream):
            def read1(self, size: int = -1) -> bytes:
                data = super().read1(size)
                if not data:
                    raise OSError("reset")
                return data

        got: list[bytes] = []
        result = self.fish(monkeypatch, Half(bytes(40_000))).synthesize("Привет", on_audio=lambda w: got.append(w) or True)
        assert result.success and got

    def test_choice_moves_between_providers(self, monkeypatch) -> None:
        fish = self.fish(monkeypatch, Stream(b""))
        cartesia = CartesiaTTS(_pool("CARTESIA"), voices={"ru": "sergei"})
        router = FallbackTTS([fish, cartesia])
        router.set_voice("fish:xyz", "ru")
        assert fish.voice_for("ru") == "fish:xyz" and cartesia.voices["ru"] == "sergei"
        router.set_voice("pavel", "ru")
        assert fish.voice_for("ru") == "" and cartesia.voices["ru"] == "pavel"
        assert not fish.synthesize("Привет").success and self.sent == []

    def test_names_in_the_list(self, monkeypatch) -> None:
        fish = self.fish(monkeypatch, Stream(b""))
        monkeypatch.setattr("assistant.voice.fish_tts.get_json", lambda *_a, **_k: {"title": "голос"})
        assert fish.get_voices("ru") == [{"id": "fish:abc", "name": "Голос - Fish Audio", "language": "ru"}]

        def down(*_a, **_k):
            raise ProviderUnavailable("down")

        other = self.fish(monkeypatch, Stream(b""))
        monkeypatch.setattr("assistant.voice.fish_tts.get_json", down)
        assert other.get_voices("ru")[0]["id"] == "fish:abc"


def test_style_has_its_own_voice(gui_app) -> None:  # noqa: F811
    app = gui_app
    app.set_voice("pavel", "ru")
    app.use_style_voice("ice", {"ru": "fish:cold"})
    assert app.voice_for("ru") == "fish:cold" and app.voice_for("es") != "fish:cold"
    tts = app.voice_channel().tts
    assert tts.primary.voice_for("ru") == "fish:cold"
    app.set_voice("sergei", "ru")  # only for this style
    assert app.voice_for("ru") == "sergei"
    app.use_style_voice("pixel", {})
    assert app.voice_for("ru") == "pavel" and tts.primary.voice_for("ru") == ""
    app.use_style_voice("ice", {"ru": "fish:cold"})
    assert app.voice_for("ru") == "sergei"
