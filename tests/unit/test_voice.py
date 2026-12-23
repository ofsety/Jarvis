"""Unit tests for voice subsystem."""
from __future__ import annotations

from unittest.mock import patch

import pytest

from assistant.voice.config import AudioConfig, SpeechConfig, VoiceStyle
from assistant.voice.base import (
    STTProvider,
    TTSProvider,
    STTResult,
    TTSResult,
)
from assistant.voice.audio import AudioManager, AudioState
from assistant.voice.channel import VoiceChannel


class TestAudioConfig:
    def test_defaults(self) -> None:
        config = AudioConfig()
        assert config.sample_rate == 16000
        assert config.channels == 1
        assert config.format_bits == 16

    def test_to_dict(self) -> None:
        config = AudioConfig(sample_rate=44100)
        d = config.to_dict()
        assert d["sample_rate"] == 44100


class TestSpeechConfig:
    def test_defaults(self) -> None:
        config = SpeechConfig()
        assert config.stt_provider == "router"
        assert config.tts_provider == "router"
        assert config.language == "auto"
        assert config.style == VoiceStyle.NEUTRAL

    def test_custom(self) -> None:
        config = SpeechConfig(
            stt_provider="google",
            language="es",
            style=VoiceStyle.FRIENDLY,
        )
        assert config.stt_provider == "google"
        assert config.language == "es"
        assert config.style == VoiceStyle.FRIENDLY


class TestSTTResult:
    def test_creation(self) -> None:
        result = STTResult(text="Hello", confidence=0.95, language="en")
        assert result.text == "Hello"
        assert result.confidence == 0.95
        assert result.is_empty is False

    def test_empty(self) -> None:
        result = STTResult(text="   ")
        assert result.is_empty is True


class TestTTSResult:
    def test_success(self) -> None:
        result = TTSResult(success=True, audio_data=b"audio", duration=1.5)
        assert result.success is True
        assert result.audio_data == b"audio"

    def test_failure(self) -> None:
        result = TTSResult(success=False, error="Provider not available")
        assert result.success is False
        assert result.error == "Provider not available"


class StubSTT(STTProvider):
    """Stub STT for testing."""

    name = "stub_stt"

    def __init__(self, text: str = "hello") -> None:
        super().__init__()
        self._text = text

    def transcribe(self, audio_data: bytes, **kwargs: object) -> STTResult:
        return STTResult(text=self._text, confidence=0.9)

    def is_available(self) -> bool:
        return True


class StubTTS(TTSProvider):
    """Stub TTS for testing."""

    name = "stub_tts"

    def __init__(self) -> None:
        super().__init__()
        self.spoken_texts: list[str] = []

    def synthesize(self, text: str, **kwargs: object) -> TTSResult:
        self.spoken_texts.append(text)
        return TTSResult(success=True, audio_data=b"fake_audio", duration=1.0)

    def is_available(self) -> bool:
        return True


class TestAudioManager:
    def test_creation(self) -> None:
        manager = AudioManager()
        assert manager.state == AudioState.IDLE

    def test_stop_event(self) -> None:
        manager = AudioManager()
        assert manager.is_stopped is False
        manager.stop()
        assert manager.is_stopped is True

    def test_pause_resume(self) -> None:
        manager = AudioManager()
        manager.pause()
        assert manager.state == AudioState.PAUSED
        manager.resume()
        assert manager.state == AudioState.IDLE

    def test_calculate_energy(self) -> None:
        import struct
        data = struct.pack("4h", 100, -200, 300, -400)
        energy = AudioManager._calculate_energy(data)
        assert energy > 0

    def test_calculate_energy_empty(self) -> None:
        energy = AudioManager._calculate_energy(b"")
        assert energy == 0


class TestVoiceChannel:
    def test_creation(self) -> None:
        stt = StubSTT()
        tts = StubTTS()
        channel = VoiceChannel(stt, tts)
        assert channel.stt is stt
        assert channel.tts is tts

    def test_speak(self) -> None:
        stt = StubSTT()
        tts = StubTTS()
        channel = VoiceChannel(stt, tts)

        result = channel.speak("Hello world", block=False)
        assert result.success is True
        # Non-blocking speech runs in a background thread.
        import time
        for _ in range(50):
            if tts.spoken_texts:
                break
            time.sleep(0.02)
        assert "Hello world" in tts.spoken_texts

    def test_listen(self) -> None:
        stt = StubSTT(text="test transcription")
        tts = StubTTS()
        channel = VoiceChannel(stt, tts)

        # Mock audio recording to return empty (no PyAudio)
        with patch.object(channel.audio, "record", return_value=b"audio_data"):
            result = channel.listen(duration=5.0)

        assert result.text == "test transcription"

    def test_stop_speaking(self) -> None:
        stt = StubSTT()
        tts = StubTTS()
        channel = VoiceChannel(stt, tts)
        channel.stop_speaking()
        assert channel.audio.is_stopped is True

    def test_repr(self) -> None:
        stt = StubSTT()
        tts = StubTTS()
        channel = VoiceChannel(stt, tts)
        r = repr(channel)
        assert "stub_stt" in r
        assert "stub_tts" in r


class TestSTTProvider:
    def test_base_cannot_be_instantiated(self) -> None:
        with pytest.raises(TypeError):
            STTProvider()  # type: ignore


class TestTTSProvider:
    def test_base_cannot_be_instantiated(self) -> None:
        with pytest.raises(TypeError):
            TTSProvider()  # type: ignore


class TestPyttsx3TTS:
    """Tests for the pyttsx3 (SAPI5) TTS provider."""

    def test_is_available(self) -> None:
        from assistant.voice.pyttsx3_provider import Pyttsx3TTS

        tts = Pyttsx3TTS()
        # Availability depends on installed SAPI5 voices; the call must not raise.
        assert isinstance(tts.is_available(), bool)

    def test_synthesize_rejects_empty_text(self) -> None:
        from assistant.voice.pyttsx3_provider import Pyttsx3TTS

        tts = Pyttsx3TTS()
        result = tts.synthesize("   ")
        assert result.success is False
        assert result.error

    def test_speak_uses_provider(self) -> None:
        from assistant.voice.pyttsx3_provider import Pyttsx3TTS

        tts = Pyttsx3TTS()
        with patch.object(tts, "synthesize") as mock_synth:
            mock_synth.return_value = TTSResult(success=True, duration=0.5)
            tts.speak("Привет мир")
        mock_synth.assert_called_once_with("Привет мир")

    def test_set_voice_without_engine_fails(self) -> None:
        from assistant.voice.pyttsx3_provider import Pyttsx3TTS

        tts = Pyttsx3TTS()
        tts._engine = None
        tts._voices = []
        # Must not raise even if pyttsx3 is unusable in the environment.
        assert tts.set_voice("nonexistent-voice") in (True, False)

    def test_stop_is_safe_when_idle(self) -> None:
        from assistant.voice.pyttsx3_provider import Pyttsx3TTS

        tts = Pyttsx3TTS()
        # Interruption must be safe even if nothing is being spoken.
        tts.stop()


class TestPyttsx3VoiceSelection:
    """Voice picking by language must work before any synthesis happened."""

    def _tts(self):
        from assistant.voice.pyttsx3_provider import Pyttsx3TTS

        return Pyttsx3TTS()

    def test_list_voices_is_self_initializing(self) -> None:
        tts = self._tts()
        # get_voices() is documented to be callable on a fresh instance.
        assert isinstance(tts.get_voices(), list)

    def test_set_voice_for_language_picks_matching_voice(self) -> None:
        tts = self._tts()
        try:
            voices = tts.get_voices()
        except Exception:
            pytest.skip("pyttsx3/SAPI5 not available in this environment")

        if not voices:
            pytest.skip("no SAPI5 voices installed")

        tts.set_voice_for_language("ru")
        russian = tts.current_voice

        tts.set_voice_for_language("en")
        english = tts.current_voice

        # "ru" must resolve to a Russian voice, not the default English one.
        assert russian is not None
        assert english is not None
        assert russian != english

    def test_unknown_language_keeps_previous_voice(self) -> None:
        tts = self._tts()
        try:
            voices = tts.get_voices()
        except Exception:
            pytest.skip("pyttsx3/SAPI5 not available in this environment")

        if not voices:
            pytest.skip("no SAPI5 voices installed")

        tts.set_voice_for_language("en")
        before = tts.current_voice
        tts.set_voice_for_language("zz")
        assert tts.current_voice == before