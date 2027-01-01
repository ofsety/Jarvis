"""Cloud speech-to-text adapters: Groq Whisper, Cartesia ink-whisper, NVIDIA Riva.

All three accept a WAV clip and return :class:`STTResult`. Keys come from the
shared :class:`KeyPool` of the provider, so an exhausted Groq key used by the
LLM is also skipped for STT.

Verified live on 2026-12-22: Groq ``whisper-large-v3-turbo`` and Cartesia
``ink-whisper`` transcribed Russian speech and detected the language.
NVIDIA Riva needs a function id from build.nvidia.com (config ``stt.nvidia``).
"""
from __future__ import annotations

import logging
import re
from typing import Any

from assistant.config.secrets import ApiKey
from assistant.llm.base import ProviderError, ProviderUnavailable
from assistant.llm.http import post_multipart
from assistant.llm.keypool import KeyPool
from assistant.voice.base import STTProvider, STTResult
from assistant.voice.config import AudioConfig, SpeechConfig
from assistant.voice.wav import ensure_wav

logger = logging.getLogger(__name__)

#: Whisper returns language names ("russian") in verbose_json.
_LANG_NAMES = {
    "russian": "ru", "english": "en", "ukrainian": "uk", "spanish": "es",
}
SUPPORTED_LANGUAGES = ("ru", "uk", "en", "es")


def normalize_language(value: str | None) -> str:
    text = (value or "").strip().lower()
    return _LANG_NAMES.get(text, text[:2] if text else "")

#: Whisper learned from subtitles and writes their last lines when there is only noise.
_PHANTOM = re.compile(
    r"(?:редактор субтитров.*|корректор \w\.\s?\w+|субтитры (?:сделал|делал|создавал|подогнал|предоставил).*"
    r"|продолжение следует|спасибо за (?:просмотр|внимание)(?: и подпис\w+)?|подписывайтесь на (?:мой |наш )?канал"
    r"|(?:thank you|thanks) for watching|subt[ií]tulos (?:realizados )?por .*|amara\.org"
    r"|дякую за перегляд)[\s.!…]*", re.IGNORECASE)


def is_phantom(text: str) -> bool:
    return bool(_PHANTOM.fullmatch(text.strip()))


class _PooledSTT(STTProvider):
    """Base for HTTP STT providers using a key pool."""

    url: str = ""

    def __init__(
        self,
        pool: KeyPool,
        *,
        model: str,
        config: SpeechConfig | None = None,
        audio_config: AudioConfig | None = None,
        timeout: float = 60.0,
    ) -> None:
        super().__init__(config)
        self.pool = pool
        self.model = model
        self.timeout = timeout
        self._audio_config = audio_config or AudioConfig()
        self.last_error = ""

    def is_available(self) -> bool:
        return self.pool.has_usable_key()

    def _language(self, kwargs: dict[str, Any]) -> str:
        lang = str(kwargs.get("language") or self._config.language or "auto").lower()
        return "" if lang in ("", "auto") else lang[:2]

    def _headers(self, key: ApiKey) -> dict[str, str]:
        raise NotImplementedError

    def _fields(self, language: str) -> list[tuple[str, str]]:
        raise NotImplementedError

    def transcribe(self, audio_data: bytes, **kwargs: Any) -> STTResult:
        if not audio_data:
            return STTResult(text="", error="empty audio")
        wav = ensure_wav(audio_data, self._audio_config)
        language = self._language(kwargs)
        fields = self._fields(language)

        def _send(key: ApiKey) -> Any:
            data, headers = post_multipart(
                self.url, fields, [("file", "speech.wav", wav, "audio/wav")],
                timeout=self.timeout, headers=self._headers(key),
            )
            return _Res(data, headers)

        try:
            res = self.pool.call(_send)
        except ProviderError as exc:
            self.last_error = f"{type(exc).__name__}: {str(exc)[:120]}"
            raise
        data = res.data  # type: ignore[attr-defined]
        self.last_error = ""
        text = str(data.get("text") or "").strip()
        if is_phantom(text):
            logger.info("noise taken for subtitles: dropped")
            text = ""
        detected = normalize_language(data.get("language")) or language
        return STTResult(text=text, confidence=0.9 if text else 0.0, language=detected)


class _Res:
    __slots__ = ("data", "headers")

    def __init__(self, data: dict[str, Any], headers: dict[str, str]) -> None:
        self.data = data
        self.headers = headers


class GroqSTT(_PooledSTT):
    name = "groq"
    url = "https://api.groq.com/openai/v1/audio/transcriptions"

    def _headers(self, key: ApiKey) -> dict[str, str]:
        return {"Authorization": f"Bearer {key.reveal()}"}

    def _fields(self, language: str) -> list[tuple[str, str]]:
        fields = [("model", self.model), ("response_format", "verbose_json"), ("temperature", "0")]
        if language:
            fields.append(("language", language))
        return fields


class CartesiaSTT(_PooledSTT):
    name = "cartesia"
    url = "https://api.cartesia.ai/stt"

    def __init__(self, pool: KeyPool, *, api_version: str = "2026-03-01", **kw: Any) -> None:
        super().__init__(pool, **kw)
        self.api_version = api_version

    def _headers(self, key: ApiKey) -> dict[str, str]:
        return {"X-API-Key": key.reveal(), "Cartesia-Version": self.api_version}

    def _fields(self, language: str) -> list[tuple[str, str]]:
        fields = [("model", self.model)]
        if language:
            fields.append(("language", language))
        return fields


class NvidiaRivaSTT(STTProvider):
    """NVIDIA Riva ASR on build.nvidia.com via gRPC.

    Optional: requires ``nvidia-riva-client`` and a ``function_id``.
    """

    name = "nvidia"

    def __init__(
        self,
        pool: KeyPool,
        *,
        function_id: str,
        server: str = "grpc.nvcf.nvidia.com:443",
        config: SpeechConfig | None = None,
        audio_config: AudioConfig | None = None,
    ) -> None:
        super().__init__(config)
        self.pool = pool
        self.function_id = function_id
        self.server = server
        self._audio_config = audio_config or AudioConfig()
        self.last_error = ""

    def is_available(self) -> bool:
        if not self.function_id or not self.pool.has_usable_key():
            return False
        try:
            import riva.client  # noqa: F401
        except Exception:
            return False
        return True

    def transcribe(self, audio_data: bytes, **kwargs: Any) -> STTResult:
        import riva.client

        wav = ensure_wav(audio_data, self._audio_config)
        lang = str(kwargs.get("language") or self._config.language or "ru").lower()
        code = {"ru": "ru-RU", "en": "en-US", "uk": "uk-UA", "es": "es-ES"}.get(lang[:2], "ru-RU")

        def _send(key: ApiKey) -> Any:
            try:
                auth = riva.client.Auth(
                    None, True, self.server,
                    [["function-id", self.function_id], ["authorization", "Bearer " + key.reveal()]],
                )
                asr = riva.client.ASRService(auth)
                cfg = riva.client.RecognitionConfig(
                    language_code=code, max_alternatives=1, enable_automatic_punctuation=True,
                )
                resp = asr.offline_recognize(wav, cfg)
            except Exception as exc:  # grpc errors -> provider taxonomy
                raise ProviderUnavailable(f"riva: {type(exc).__name__}: {str(exc)[:160]}") from exc
            text = " ".join(
                r.alternatives[0].transcript for r in resp.results if r.alternatives
            ).strip()
            return _Res({"text": text, "language": lang[:2]}, {})

        res = self.pool.call(_send)
        return STTResult(text=res.data["text"], confidence=0.9, language=res.data["language"])  # type: ignore[attr-defined]
