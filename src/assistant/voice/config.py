"""Audio and voice configuration.

Defines configuration dataclasses and enums for voice input/output.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any


class VoiceStyle(Enum):
    """Voice speaking styles."""
    NEUTRAL = "neutral"
    FORMAL = "formal"
    CASUAL = "casual"
    FRIENDLY = "friendly"
    PROFESSIONAL = "professional"


@dataclass
class AudioConfig:
    """Configuration for audio input/output.

    Attributes:
        sample_rate: Audio sample rate in Hz
        channels: Number of audio channels (1=mono, 2=stereo)
        chunk_size: Frames per buffer for recording/playback
        format_bits: Bit depth (16 or 32)
        input_device: Input device index or name
        output_device: Output device index or name
    """
    sample_rate: int = 16000
    channels: int = 1
    chunk_size: int = 1024
    format_bits: int = 16
    input_device: int | str | None = None
    output_device: int | str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "sample_rate": self.sample_rate,
            "channels": self.channels,
            "chunk_size": self.chunk_size,
            "format_bits": self.format_bits,
        }


@dataclass
class SpeechConfig:
    """Configuration for speech recognition and synthesis.

    Attributes:
        stt_provider: kept for compatibility; order comes from [stt] config
        tts_provider: kept for compatibility; order comes from [tts] config
        language: Language code (e.g., "en", "es", "auto")
        voice_id: TTS voice identifier
        speaking_rate: Words per minute for TTS
        style: Voice speaking style
        energy_threshold: Minimum audio energy for voice detection
        pause_threshold: Seconds of silence to end recording
        dynamic_energy: Auto-adjust energy threshold
        wake_word: Optional wake word to activate listening
    """
    stt_provider: str = "router"
    tts_provider: str = "router"
    language: str = "auto"
    voice_id: str | None = None
    speaking_rate: int = 150
    style: VoiceStyle = VoiceStyle.NEUTRAL
    energy_threshold: int = 4000
    pause_threshold: float = 0.8
    dynamic_energy: bool = True
    wake_word: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "stt_provider": self.stt_provider,
            "tts_provider": self.tts_provider,
            "language": self.language,
            "voice_id": self.voice_id,
            "speaking_rate": self.speaking_rate,
            "style": self.style.value,
        }