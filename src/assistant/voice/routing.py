"""Separate STT and TTS routing with fallback.

LLM, STT and TTS are routed independently: a Groq LLM outage must not
disable Groq STT unless the key itself is cooling down (pools are shared,
so that case is handled automatically).
"""
from __future__ import annotations

import logging
from typing import Any, Callable, Sequence

from assistant.i18n import tr
from assistant.llm.base import ProviderError
from assistant.voice.base import STTProvider, STTResult, TTSProvider, TTSResult

logger = logging.getLogger(__name__)

EventCallback = Callable[[str, dict[str, object]], None]


class FallbackSTT(STTProvider):
    name = "stt_router"

    def __init__(self, providers: Sequence[STTProvider], on_event: EventCallback | None = None) -> None:
        super().__init__(None)
        self.providers = list(providers)
        self.on_event = on_event
        self.last_used = ""
        self.last_errors: dict[str, str] = {}

    def is_available(self) -> bool:
        return any(p.is_available() for p in self.providers)

    def transcribe(self, audio_data: bytes, **kwargs: Any) -> STTResult:
        errors: list[str] = []
        for provider in self.providers:
            if not provider.is_available():
                continue
            try:
                result = provider.transcribe(audio_data, **kwargs)
            except ProviderError as exc:
                msg = f"{provider.name}: {type(exc).__name__}"
                errors.append(msg)
                self.last_errors[provider.name] = str(exc)[:160]
                self._emit("stt_fallback", {"provider": provider.name, "error": type(exc).__name__})
                continue
            except Exception as exc:  # unexpected adapter bug: try next
                logger.warning("STT %s crashed: %s", provider.name, exc, exc_info=True)
                errors.append(f"{provider.name}: {type(exc).__name__}")
                continue
            self.last_used = provider.name
            self.last_errors.pop(provider.name, None)
            return result
        return STTResult(text="", error=tr("все STT недоступны: ") + ("; ".join(errors) or tr("нет ключей")))

    def _emit(self, kind: str, data: dict[str, object]) -> None:
        if self.on_event:
            try:
                self.on_event(kind, data)
            except Exception:  # pragma: no cover
                pass


class FallbackTTS(TTSProvider):
    name = "tts_router"

    def __init__(self, providers: Sequence[TTSProvider], on_event: EventCallback | None = None) -> None:
        super().__init__(None)
        self.providers = list(providers)
        self.on_event = on_event
        self.last_used = ""
        self.last_errors: dict[str, str] = {}

    def is_available(self) -> bool:
        return any(p.is_available() for p in self.providers)

    @property
    def primary(self) -> TTSProvider | None:
        return self.providers[0] if self.providers else None

    @property
    def streams(self) -> bool:
        """Some provider hands the sound over while it is being made (``on_audio``)."""
        return any(getattr(p, "streams", False) for p in self.providers)

    def get_voices(self, language: str = "") -> list[dict[str, str]]:  # type: ignore[override]
        """Voices to choose from, of all the providers that have a list of their own."""
        found: list[dict[str, str]] = []
        for p in self.providers:
            if hasattr(p, "pool"):  # not the voices of Windows: they are the last resort
                found += p.get_voices(language)  # type: ignore[call-arg]
        return found

    def set_voice(self, voice_id: str, language: str = "ru") -> bool:  # type: ignore[override]
        """Every provider hears about the choice: the one whose voice it is speaks from now on."""
        ok = False
        for p in self.providers:
            if hasattr(p, "pool"):
                ok = bool(p.set_voice(voice_id, language)) or ok  # type: ignore[call-arg]
        return ok

    def synthesize(self, text: str, **kwargs: Any) -> TTSResult:
        errors: list[str] = []
        for provider in self.providers:
            if not provider.is_available():
                continue
            try:
                result = provider.synthesize(text, **kwargs)
            except ProviderError as exc:
                errors.append(f"{provider.name}: {type(exc).__name__}")
                self.last_errors[provider.name] = str(exc)[:160]
                if self.on_event:
                    self.on_event("tts_fallback", {"provider": provider.name, "error": type(exc).__name__})
                continue
            except Exception as exc:
                logger.warning("TTS %s crashed: %s", provider.name, exc, exc_info=True)
                errors.append(f"{provider.name}: {type(exc).__name__}")
                continue
            if result.success:
                self.last_used = provider.name
                return result
            errors.append(f"{provider.name}: {result.error}")
            if "no Fish voice" not in str(result.error):  # that only means another voice was chosen
                logger.warning("TTS %s did not speak: %s", provider.name, result.error)
        return TTSResult(success=False, error=tr("все TTS недоступны: ") + ("; ".join(errors) or tr("нет ключей")))

    def synthesize_as(self, text: str, voice_id: str, language: str) -> bytes | None:
        """A recording in exactly this voice, without playing it; None if its provider cannot now."""
        from assistant.voice.fish_tts import PREFIX

        for p in self.providers:
            fish = voice_id.startswith(PREFIX)
            if hasattr(p, "pool") and (p.name == "fish") == fish and p.is_available():
                result = p.synthesize(text, voice_id=voice_id, language=language)
                return result.audio_data if result.success else None
        return None

    def set_rate(self, rate: int) -> bool:
        ok = False
        for p in self.providers:
            setter = getattr(p, "set_rate", None)
            if setter:
                ok = bool(setter(rate)) or ok
        return ok

    def set_volume(self, volume: float) -> bool:
        ok = False
        for p in self.providers:
            setter = getattr(p, "set_volume", None)
            if setter:
                ok = bool(setter(volume)) or ok
        return ok

    def stop(self) -> None:
        for p in self.providers:
            stop = getattr(p, "stop", None)
            if stop:
                try:
                    stop()
                except Exception:
                    pass
