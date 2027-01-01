"""Voice subsystem: speech-to-text, text-to-speech, and audio management.

Implements the voice input/output described in ARCHITECTURE.md sections 17-18.
Provides abstractions for STT/TTS providers and audio management.
"""
from __future__ import annotations

import logging

from assistant.voice.config import (
    AudioConfig,
    SpeechConfig,
    VoiceStyle,
)
from assistant.voice.base import (
    STTProvider,
    TTSProvider,
    STTResult,
    TTSResult,
    AudioError,
)
from assistant.voice.audio import AudioManager, AudioState
from assistant.voice.channel import VoiceChannel
from assistant.voice.pyttsx3_provider import Pyttsx3TTS
from assistant.voice.routing import FallbackSTT, FallbackTTS
from assistant.voice.wav import pcm_to_wav

logger = logging.getLogger(__name__)

__all__ = [
    "AudioConfig",
    "SpeechConfig",
    "VoiceStyle",
    "STTProvider",
    "TTSProvider",
    "STTResult",
    "TTSResult",
    "AudioError",
    "Pyttsx3TTS",
    "FallbackSTT",
    "FallbackTTS",
    "AudioManager",
    "AudioState",
    "VoiceChannel",
    "build_stt",
    "build_tts",
    "create_voice_channel",
    "pcm_to_wav",
]


def build_stt(providers=None, config: SpeechConfig | None = None,  # type: ignore[no-untyped-def]
              audio_config: AudioConfig | None = None, on_event=None) -> FallbackSTT:
    """STT chain from ``[stt] order``: Groq -> Cartesia -> NVIDIA (configurable)."""
    from assistant.llm.factory import build_providers
    from assistant.voice.cloud_stt import CartesiaSTT, GroqSTT, NvidiaRivaSTT

    ps = providers or build_providers(on_event=on_event)
    stt_cfg = ps.config.stt
    speech = config or SpeechConfig(language=str(stt_cfg.get("language", "auto")))
    chain: list[STTProvider] = []
    for name in stt_cfg.get("order", ["groq", "cartesia", "nvidia"]):
        section = dict(stt_cfg.get(name, {}))
        if name == "groq":
            chain.append(GroqSTT(ps.pool("groq"), model=str(section.get("model", "whisper-large-v3-turbo")),
                                 config=speech, audio_config=audio_config))
        elif name == "cartesia":
            chain.append(CartesiaSTT(ps.pool("cartesia"), model=str(section.get("model", "ink-whisper")),
                                     api_version=str(ps.config.tts.get("cartesia", {}).get("api_version", "2026-03-01")),
                                     config=speech, audio_config=audio_config))
        elif name == "nvidia":
            chain.append(NvidiaRivaSTT(ps.pool("nvidia"), function_id=str(section.get("function_id", "")),
                                       server=str(section.get("server", "grpc.nvcf.nvidia.com:443")),
                                       config=speech, audio_config=audio_config))
        else:
            logger.warning("Unknown STT provider in config: %s", name)
    return FallbackSTT(chain, on_event=on_event)


def build_tts(providers=None, config: SpeechConfig | None = None, on_event=None) -> FallbackTTS:  # type: ignore[no-untyped-def]
    """TTS chain from ``[tts] order``: Fish (only if its voice was chosen) -> Cartesia -> pyttsx3 (offline)."""
    from assistant.llm.factory import build_providers
    from assistant.voice.cartesia_tts import CartesiaTTS

    ps = providers or build_providers(on_event=on_event)
    tts_cfg = ps.config.tts
    speech = config or SpeechConfig()
    chain: list[TTSProvider] = []
    for name in tts_cfg.get("order", ["cartesia", "pyttsx3"]):
        if name == "fish":
            from assistant.voice.fish_tts import FishTTS

            f = dict(tts_cfg.get("fish", {}))
            chain.append(FishTTS(ps.pool("fish"), model=str(f.get("model", "s2.1-pro-free")),
                                 latency=str(f.get("latency", "low")), voices=list(f.get("voices", [])),
                                 choice=dict(tts_cfg.get("choice", {})), allow_paid=ps.config.allow_paid,
                                 config=speech))
        elif name == "cartesia":
            c = dict(tts_cfg.get("cartesia", {}))
            chain.append(CartesiaTTS(
                ps.pool("cartesia"),
                model=str(c.get("model", "sonic-3")),
                api_version=str(c.get("api_version", "2026-03-01")),
                sample_rate=int(c.get("sample_rate", 22050)),
                voices=dict(c.get("voices", {})),
                speed=str(c.get("speed", "normal")),
                config=speech,
            ))
        elif name == "pyttsx3":
            chain.append(Pyttsx3TTS(config=speech))
        else:
            logger.warning("Unknown TTS provider in config: %s", name)
    return FallbackTTS(chain, on_event=on_event)


def create_voice_channel(
    providers=None,  # type: ignore[no-untyped-def]
    config: SpeechConfig | None = None,
    audio_config: AudioConfig | None = None,
    on_event=None,  # type: ignore[no-untyped-def]
    **_legacy: object,
) -> VoiceChannel:
    """Build a VoiceChannel with routed cloud STT/TTS.

    Legacy keyword arguments (``stt_provider``, ``tts_provider``) are
    accepted and ignored: provider order now comes from configuration.
    """
    from assistant.llm.factory import build_providers

    ps = providers or build_providers(on_event=on_event)
    stt = build_stt(ps, config, audio_config, on_event)
    tts = build_tts(ps, config, on_event)
    if config and config.speaking_rate:
        tts.set_rate(int(config.speaking_rate))
    channel = VoiceChannel(stt=stt, tts=tts, audio_config=audio_config)
    channel.speech = config  # shared by all providers: the language can change on the fly
    return channel
