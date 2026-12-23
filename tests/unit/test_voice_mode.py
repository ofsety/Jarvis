"""Unit tests for the voice-mode helpers in run.py.

The voice loop lives in the executable entry point rather than the package, so
these tests import it the same way the user does.
"""
from __future__ import annotations

import os
import sys
import threading
import time

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))

import run  # noqa: E402
from assistant.voice.config import AudioConfig  # noqa: E402


class FakeChannel:
    """Minimal VoiceChannel stand-in."""

    def __init__(self) -> None:
        self.stopped = 0
        self.spoken: list[str] = []

    def speak(self, text: str, block: bool = True):
        from assistant.voice.base import TTSResult

        self.spoken.append(text)
        return TTSResult(success=True)

    def stop_speaking(self) -> None:
        self.stopped += 1


class TestSpeakInterruptible:
    """Speech must stay interruptible and must always join its watcher."""

    def test_speaks_and_returns_result(self) -> None:
        channel = FakeChannel()
        result = run._speak_interruptible(channel, "Привет")
        assert channel.spoken == ["Привет"]
        assert result.success is True

    def test_watcher_thread_is_joined(self) -> None:
        """A leaked watcher thread would linger for the whole session."""
        before = {t.name for t in threading.enumerate()}
        run._speak_interruptible(FakeChannel(), "тест")
        # Give the daemon thread a moment to exit on its own.
        for _ in range(30):
            leaked = [t for t in threading.enumerate() if t.name not in before]
            if not leaked:
                break
            threading.Event().wait(0.05)
        assert not [t for t in threading.enumerate() if t.name not in before]

    def test_watcher_stops_on_exception(self) -> None:
        """A failure inside speak() must still stop the watcher."""

        class Boom(FakeChannel):
            def speak(self, text: str, block: bool = True):
                raise RuntimeError("tts died")

        before = {t.name for t in threading.enumerate()}
        with pytest.raises(RuntimeError):
            run._speak_interruptible(Boom(), "x")
        for _ in range(30):
            leaked = [t for t in threading.enumerate() if t.name not in before]
            if not leaked:
                break
            threading.Event().wait(0.05)
        assert not [t for t in threading.enumerate() if t.name not in before]


class TestWatchKeyToStop:
    """The key watcher must react to a key press and then exit.

    A real keystroke cannot be produced from Python (``msvcrt.putwch`` writes
    to the output buffer, ``kbhit`` reads the input one), so
    ``run._console_key_pressed`` is replaced instead.
    """

    @staticmethod
    def _run_watcher(monkeypatch, channel, keys, expect_interrupt=True, timeout=5.0):
        """Feed ``keys`` (True = a keystroke is pending) to the watcher."""
        pending = list(keys)

        def fake_pressed() -> bool:
            return bool(pending) and pending.pop(0)

        read = []
        # run.py is a shim; patch the module that owns the code.
        monkeypatch.setattr(run._impl, "_console_key_pressed", fake_pressed)
        monkeypatch.setattr(run._impl, "_console_read_key", lambda: read.append(1))

        stop_event = threading.Event()
        thread = threading.Thread(
            target=run._watch_key_to_stop, args=(channel, stop_event), daemon=True
        )
        thread.start()

        if not expect_interrupt:
            # Nothing will ever press again, so the watcher has to be stopped.
            deadline = time.time() + 3.0
            while time.time() < deadline and pending:
                time.sleep(0.01)
            time.sleep(0.2)
            stop_event.set()

        thread.join(timeout=timeout)
        assert not thread.is_alive(), "watcher did not exit"
        stop_event.set()
        return len(read)

    def test_reacts_to_key_during_playback(self, monkeypatch) -> None:
        channel = FakeChannel()
        self._run_watcher(monkeypatch, channel, [False, False, True])
        assert channel.stopped == 1

    def test_drains_stale_keys_first(self, monkeypatch) -> None:
        """Stale keystrokes are consumed, not treated as an interrupt."""
        channel = FakeChannel()
        consumed = self._run_watcher(
            monkeypatch, channel, [True, True, True], expect_interrupt=False
        )
        assert consumed == 3
        assert channel.stopped == 0

    def test_drain_then_interrupt(self, monkeypatch) -> None:
        channel = FakeChannel()
        self._run_watcher(monkeypatch, channel, [True, True, False, True])
        assert channel.stopped == 1

    def test_exits_on_stop_event_without_key(self) -> None:
        """With no key press the watcher must still terminate."""
        channel = FakeChannel()
        stop_event = threading.Event()
        stop_event.set()
        thread = threading.Thread(
            target=run._watch_key_to_stop, args=(channel, stop_event), daemon=True
        )
        thread.start()
        thread.join(timeout=5.0)
        assert not thread.is_alive()
        assert channel.stopped == 0

    def test_missing_msvcrt_is_harmless(self, monkeypatch) -> None:
        """A non-Windows console must not break the watcher."""
        import builtins

        real_import = builtins.__import__

        def fake_import(name, *args, **kwargs):
            if name == "msvcrt":
                raise ImportError("no msvcrt")
            return real_import(name, *args, **kwargs)

        monkeypatch.setattr(builtins, "__import__", fake_import)

        channel = FakeChannel()
        stop_event = threading.Event()
        stop_event.set()
        thread = threading.Thread(
            target=run._watch_key_to_stop, args=(channel, stop_event), daemon=True
        )
        thread.start()
        thread.join(timeout=5.0)
        assert not thread.is_alive()


class TestInputDeviceResolution:
    """AudioConfig.input_device was declared but never passed to PyAudio."""

    class FakePyAudio:
        def __init__(self, devices, default_name=""):
            self._devices = devices
            self._default = default_name

        def get_device_count(self):
            return len(self._devices)

        def get_device_info_by_index(self, index):
            return self._devices[index]

        def get_default_input_device_info(self):
            for d in self._devices:
                if d["name"] == self._default:
                    return d
            return {}

    def _devices(self):
        return [
            {"name": "Speakers", "maxInputChannels": 0},
            {"name": "Microphone Array (Intel)", "maxInputChannels": 2},
            {"name": "Headset (JBL TUNE FLEX)", "maxInputChannels": 1},
        ]

    def test_none_uses_system_default(self) -> None:
        from assistant.voice.audio import AudioManager

        manager = AudioManager(AudioConfig())
        assert manager._resolve_input_device(self.FakePyAudio(self._devices())) is None

    def test_index_passthrough(self) -> None:
        from assistant.voice.audio import AudioManager

        manager = AudioManager(AudioConfig(input_device=2))
        assert manager._resolve_input_device(self.FakePyAudio(self._devices())) == 2

    def test_name_match(self) -> None:
        from assistant.voice.audio import AudioManager

        manager = AudioManager(AudioConfig(input_device="jbl"))
        assert manager._resolve_input_device(self.FakePyAudio(self._devices())) == 2

    def test_name_match_is_case_insensitive(self) -> None:
        from assistant.voice.audio import AudioManager

        manager = AudioManager(AudioConfig(input_device="INTEL"))
        assert manager._resolve_input_device(self.FakePyAudio(self._devices())) == 1

    def test_unknown_name_falls_back(self) -> None:
        from assistant.voice.audio import AudioManager

        manager = AudioManager(AudioConfig(input_device="nope"))
        assert manager._resolve_input_device(self.FakePyAudio(self._devices())) is None

    def test_output_only_device_is_skipped(self) -> None:
        from assistant.voice.audio import AudioManager

        manager = AudioManager(AudioConfig(input_device="speakers"))
        assert manager._resolve_input_device(self.FakePyAudio(self._devices())) is None


class TestMeasureLevel:
    """Distinguishing a muted microphone from a quiet room."""

    def test_reports_silent_for_flat_audio(self) -> None:
        from assistant.voice.audio import AudioManager

        manager = AudioManager(AudioConfig())
        manager.record = lambda duration=None: b"\x00\x00" * 4000
        level = manager.measure_level()
        assert level["bytes"] == 8000
        assert level["silent"] is True

    def test_reports_signal(self) -> None:
        import audioop

        from assistant.voice.audio import AudioManager

        manager = AudioManager(AudioConfig())
        loud = b"\xff\x7f" * 4000
        assert audioop.max(loud, 2) > 100
        manager.record = lambda duration=None: loud
        level = manager.measure_level()
        assert level["silent"] is False
        assert level["peak"] > 100

    def test_empty_recording(self) -> None:
        from assistant.voice.audio import AudioManager

        manager = AudioManager(AudioConfig())
        manager.record = lambda duration=None: b""
        level = manager.measure_level()
        assert level["bytes"] == 0
        assert level["silent"] is True


class TestVoiceFlags:
    """The CLI must expose the documented voice options."""

    def test_voice_flags_exist(self) -> None:
        args = run.build_parser().parse_args(["--voice", "--lang", "ru"])
        assert args.voice is True
        assert args.lang == "ru"
        assert args.stt == "router"
        assert args.tts == "router"

    def test_stt_and_tts_overrides(self) -> None:
        args = run.build_parser().parse_args(
            ["--voice", "--stt", "google", "--tts", "pyttsx3", "--rate", "180"]
        )
        assert args.stt == "google"
        assert args.tts == "pyttsx3"
        assert args.rate == 180

    def test_test_mic_flag(self) -> None:
        assert run.build_parser().parse_args(["--test-mic"]).test_mic is True

    def test_input_device_defaults_to_none(self) -> None:
        assert run.build_parser().parse_args(["--voice"]).input_device is None


class TestTranscribeFile:
    """--transcribe proves recognition without a microphone."""

    @staticmethod
    def _wav(path, channels=1, frames=1600):
        import wave

        # wave.open() only accepts a string, not a Path.
        with wave.open(str(path), "wb") as w:
            w.setnchannels(channels)
            w.setsampwidth(2)
            w.setframerate(16000)
            if channels == 1:
                w.writeframes(b"\x00\x00" * frames)
            else:
                w.writeframes(b"\x00\x00" * frames * channels)
        return str(path)

    def test_flag_exists(self) -> None:
        args = run.build_parser().parse_args(["--transcribe", "a.wav"])
        assert args.transcribe == "a.wav"

    def test_flag_defaults_to_none(self) -> None:
        assert run.build_parser().parse_args(["--voice"]).transcribe is None

    def test_missing_file(self, capsys) -> None:
        args = run.build_parser().parse_args(["--transcribe", "нет-такого.wav"])
        assert run._run_transcribe_file(args) == 1
        assert "не найден" in capsys.readouterr().out

    def test_not_a_wav(self, capsys, tmp_path) -> None:
        bad = tmp_path / "bad.wav"
        bad.write_bytes(b"not a wav file at all")
        args = run.build_parser().parse_args(["--transcribe", str(bad)])
        assert run._run_transcribe_file(args) == 1
        assert "WAV" in capsys.readouterr().out

    @staticmethod
    def _fake_stt(monkeypatch, transcribe):
        class FakeSTT:
            name = "fake"
            last_used = "fake"

            def is_available(self):
                return True

            def transcribe(self, audio, **kw):
                return transcribe(audio, **kw)

        monkeypatch.setattr(run._impl, "_make_stt", lambda args: FakeSTT())

    def test_success(self, capsys, tmp_path, monkeypatch) -> None:
        from assistant.voice.base import STTResult

        self._fake_stt(monkeypatch, lambda audio, **kw: STTResult(text="сегодня вторник"))
        path = self._wav(tmp_path / "ok.wav")
        args = run.build_parser().parse_args(["--transcribe", path, "--lang", "ru"])
        assert run._run_transcribe_file(args) == 0
        assert "сегодня вторник" in capsys.readouterr().out

    def test_unrecognised(self, capsys, tmp_path, monkeypatch) -> None:
        from assistant.voice.base import STTResult

        self._fake_stt(monkeypatch, lambda audio, **kw: STTResult(text="", error="непонятно"))
        path = self._wav(tmp_path / "quiet.wav")
        args = run.build_parser().parse_args(["--transcribe", path])
        assert run._run_transcribe_file(args) == 1
        assert "Не распознано" in capsys.readouterr().out

    def test_no_stt_available(self, capsys, tmp_path, monkeypatch) -> None:
        class Down:
            def is_available(self):
                return False

        monkeypatch.setattr(run._impl, "_make_stt", lambda args: Down())
        path = self._wav(tmp_path / "x.wav")
        args = run.build_parser().parse_args(["--transcribe", path])
        assert run._run_transcribe_file(args) == 1
        assert "STT" in capsys.readouterr().out

    def test_stereo_is_downmixed(self, capsys, tmp_path, monkeypatch) -> None:
        """A stereo clip is downmixed to mono before recognition."""
        from assistant.voice.base import STTResult

        seen = {}

        def capture(audio, **kw):
            seen["len"] = len(audio)
            return STTResult(text="ок")

        self._fake_stt(monkeypatch, capture)
        path = self._wav(tmp_path / "stereo.wav", channels=2)
        args = run.build_parser().parse_args(["--transcribe", path])
        assert run._run_transcribe_file(args) == 0
        # 1600 frames * 2 channels -> 1600 mono samples.
        assert seen["len"] == 1600 * 2


class TestParseInputDevice:
    """--input-device accepts a numeric index or a name fragment."""

    def test_none_and_blank(self) -> None:
        assert run._parse_input_device(None) is None
        assert run._parse_input_device("") is None
        assert run._parse_input_device("   ") is None

    def test_digits_become_int(self) -> None:
        assert run._parse_input_device("21") == 21
        assert run._parse_input_device(" 7 ") == 7

    def test_text_stays_text(self) -> None:
        assert run._parse_input_device("jbl") == "jbl"
        assert run._parse_input_device("Microphone 1") == "Microphone 1"


class TestMicDiagnosticReporting:
    """The diagnostic must explain a silent microphone, not just fail."""

    def test_lists_and_prints_report(self, capsys, monkeypatch) -> None:
        from assistant.voice.audio import AudioManager

        devices = [{"index": 1, "name": "Mic", "channels": 2, "is_default": True}]

        monkeypatch.setattr(AudioManager, "list_input_devices", lambda self: devices)
        monkeypatch.setattr(
            AudioManager,
            "measure_level",
            lambda self, duration=2.0: {
                "bytes": 96000, "peak": 5, "rms": 4, "silent": True,
            },
        )

        args = run.build_parser().parse_args(["--test-mic"])
        assert run._run_mic_diagnostic(args) == 0

        out = capsys.readouterr().out
        assert "Mic" in out
        assert "молчит" in out
        assert "--input-device" in out

    def test_reports_working_microphone(self, capsys, monkeypatch) -> None:
        from assistant.voice.audio import AudioManager

        monkeypatch.setattr(AudioManager, "list_input_devices", lambda self: [])
        monkeypatch.setattr(
            AudioManager,
            "measure_level",
            lambda self, duration=2.0: {
                "bytes": 96000, "peak": 4000, "rms": 900, "silent": False,
            },
        )

        args = run.build_parser().parse_args(["--test-mic"])
        run._run_mic_diagnostic(args)
        out = capsys.readouterr().out
        assert "работает" in out
        assert "молчит" not in out

    def test_reports_no_frames(self, capsys, monkeypatch) -> None:
        from assistant.voice.audio import AudioManager

        monkeypatch.setattr(AudioManager, "list_input_devices", lambda self: [])
        monkeypatch.setattr(
            AudioManager,
            "measure_level",
            lambda self, duration=2.0: {
                "bytes": 0, "peak": 0, "rms": 0, "silent": True,
            },
        )

        args = run.build_parser().parse_args(["--test-mic"])
        run._run_mic_diagnostic(args)
        out = capsys.readouterr().out
        assert "ни одного кадра" in out
