"""Abstract base classes for STT and TTS providers.

Defines the interfaces that all voice providers must implement.
"""
from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any

from assistant.voice.config import AudioConfig, SpeechConfig

logger = logging.getLogger(__name__)


class AudioError(Exception):
    """Error during audio processing."""
    pass


@dataclass
class STTResult:
    """Result from speech-to-text processing."""
    text: str
    confidence: float = 0.0
    language: str = ""
    is_final: bool = True
    error: str | None = None

    @property
    def is_empty(self) -> bool:
        return not self.text.strip()


@dataclass
class TTSResult:
    """Result from text-to-speech processing."""
    success: bool
    audio_data: bytes | None = None
    duration: float = 0.0
    error: str | None = None


class STTProvider(ABC):
    """Abstract base class for speech-to-text providers.

    Implementations must provide transcribe() method.
    """

    name: str = "base"

    def __init__(self, config: SpeechConfig | None = None) -> None:
        self._config = config or SpeechConfig()

    @abstractmethod
    def transcribe(self, audio_data: bytes, **kwargs: Any) -> STTResult:
        """Transcribe audio data to text.

        Args:
            audio_data: Raw audio bytes
            **kwargs: Provider-specific options

        Returns:
            STTResult with transcribed text
        """
        ...

    @abstractmethod
    def is_available(self) -> bool:
        """Check if this provider is available (dependencies installed)."""
        ...

    def record_and_transcribe(
        self,
        audio_config: AudioConfig | None = None,
        duration: float | None = None,
        **kwargs: Any,
    ) -> STTResult:
        """Record audio and transcribe it.

        Convenience method that records from microphone then transcribes.
        Subclasses may override for more efficient streaming.

        Args:
            audio_config: Audio configuration
            duration: Maximum recording duration in seconds
            **kwargs: Additional transcription options

        Returns:
            STTResult with transcribed text
        """
        from assistant.voice.audio import AudioManager
        audio = AudioManager(audio_config)
        audio_data = audio.record(duration=duration)
        return self.transcribe(audio_data, **kwargs)


class TTSProvider(ABC):
    """Abstract base class for text-to-speech providers.

    Implementations must provide synthesize() method.
    """

    name: str = "base"

    def __init__(self, config: SpeechConfig | None = None) -> None:
        self._config = config or SpeechConfig()

    @abstractmethod
    def synthesize(self, text: str, **kwargs: Any) -> TTSResult:
        """Convert text to speech audio.

        Args:
            text: Text to convert to speech
            **kwargs: Provider-specific options

        Returns:
            TTSResult with audio data or error
        """
        ...

    @abstractmethod
    def is_available(self) -> bool:
        """Check if this provider is available (dependencies installed)."""
        ...

    def speak(self, text: str, **kwargs: Any) -> TTSResult:
        """Synthesize and play text.

        Args:
            text: Text to speak
            **kwargs: Additional synthesis options

        Returns:
            TTSResult from synthesis
        """
        result = self.synthesize(text, **kwargs)
        if result.success and result.audio_data:
            from assistant.voice.audio import AudioManager
            audio = AudioManager()
            audio.play(result.audio_data)
        return result

    def get_voices(self) -> list[dict[str, str]]:
        """Get available voices.

        Returns:
            List of voice info dicts with 'id' and 'name'
        """
        return []

    def set_voice(self, voice_id: str) -> bool:
        """Set the voice to use.

        Args:
            voice_id: Voice identifier

        Returns:
            True if voice was set successfully
        """
        return False