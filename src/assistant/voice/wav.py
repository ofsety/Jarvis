"""WAV helpers shared by STT/TTS adapters."""
from __future__ import annotations

import io
import wave

from assistant.voice.config import AudioConfig


def pcm_to_wav(pcm: bytes, config: AudioConfig | None = None) -> bytes:
    """Wrap raw 16-bit PCM (from AudioManager) in a WAV container."""
    cfg = config or AudioConfig()
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setnchannels(cfg.channels)
        wav.setsampwidth(cfg.format_bits // 8)
        wav.setframerate(cfg.sample_rate)
        wav.writeframes(pcm)
    return buffer.getvalue()


def ensure_wav(audio: bytes, config: AudioConfig | None = None) -> bytes:
    """Return WAV bytes: pass WAV through, wrap raw PCM."""
    if audio[:4] == b"RIFF":
        return audio
    return pcm_to_wav(audio, config)


def _data_offset(data: bytes) -> int:
    idx = data.find(b"data", 12)
    return idx + 8 if idx >= 0 else 44


def normalize_wav(data: bytes) -> bytes:
    """Rewrite a WAV header with correct sizes.

    Streaming TTS endpoints send RIFF/data sizes of 0xFFFFFFFF because the
    length is unknown when the header is written. Players then compute a
    duration of many hours; rewriting the header fixes that.
    """
    try:
        with wave.open(io.BytesIO(data), "rb") as src:
            channels, width, rate = src.getnchannels(), src.getsampwidth(), src.getframerate()
    except Exception:
        return data
    frames = data[_data_offset(data):]
    frames = frames[: len(frames) - (len(frames) % (channels * width))]
    out = io.BytesIO()
    with wave.open(out, "wb") as dst:
        dst.setnchannels(channels)
        dst.setsampwidth(width)
        dst.setframerate(rate)
        dst.writeframes(frames)
    return out.getvalue()


def wav_duration(data: bytes) -> float:
    """Duration in seconds, computed from the payload size (0.0 on error)."""
    try:
        with wave.open(io.BytesIO(data), "rb") as wav:
            rate = wav.getframerate() or 1
            frame_bytes = wav.getnchannels() * wav.getsampwidth() or 1
    except Exception:
        return 0.0
    payload = max(0, len(data) - _data_offset(data))
    return payload / float(frame_bytes * rate)
