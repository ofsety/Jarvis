"""Cartesia text-to-speech (primary TTS).

``POST https://api.cartesia.ai/tts/bytes`` returns a WAV clip. Verified live
on 2026-12-22 with ``sonic-3`` and a Russian voice (~0.8 s for one sentence).

Voices are configured per language in ``tts.cartesia.voices``; when a
language has no configured voice, the first public voice for that language
is looked up once via ``GET /voices?language=xx`` and cached.
Long texts are split into sentence chunks so playback can start early and
can be interrupted between chunks.
"""
from __future__ import annotations

import logging
import re
import threading
from typing import Any

from assistant.config.secrets import ApiKey
from assistant.llm.base import ProviderError
from assistant.llm.http import get_json, post_json_for_bytes
from assistant.llm.keypool import KeyPool
from assistant.voice.base import TTSProvider, TTSResult
from assistant.voice.config import SpeechConfig
from assistant.voice.wav import normalize_wav, wav_duration

logger = logging.getLogger(__name__)

BASE_URL = "https://api.cartesia.ai"
MAX_CHUNK_CHARS = 400

_SENTENCE_RE = re.compile(r"(?<=[.!?…])\s+")


def split_for_speech(text: str, limit: int = MAX_CHUNK_CHARS) -> list[str]:
    """Split text into sentence-sized chunks no longer than ``limit``."""
    clean = re.sub(r"[*_`#>]+", "", text or "").strip()
    if not clean:
        return []
    chunks: list[str] = []
    current = ""
    for sentence in _SENTENCE_RE.split(clean):
        sentence = sentence.strip()
        if not sentence:
            continue
        while len(sentence) > limit:
            cut = sentence.rfind(" ", 0, limit)
            cut = cut if cut > limit // 2 else limit
            chunks.append(sentence[:cut].strip())
            sentence = sentence[cut:].strip()
        if current and len(current) + 1 + len(sentence) > limit:
            chunks.append(current)
            current = sentence
        else:
            current = f"{current} {sentence}".strip()
    if current:
        chunks.append(current)
    return chunks


def detect_language(text: str, latin: str = "en") -> str:
    """Cheap script-based guess: Cyrillic -> ru/uk, Spanish letters -> es, other Latin text -> ``latin``."""
    if re.search(r"[а-яёА-ЯЁ]", text):
        return "uk" if re.search(r"[іїєґІЇЄҐ]", text) else "ru"
    if re.search(r"[ñáéíóúü¿¡]", text, re.IGNORECASE):
        return "es"
    return latin


class CartesiaTTS(TTSProvider):
    name = "cartesia"

    def __init__(
        self,
        pool: KeyPool,
        *,
        model: str = "sonic-3",
        api_version: str = "2026-03-01",
        sample_rate: int = 22050,
        voices: dict[str, str] | None = None,
        speed: str = "normal",
        config: SpeechConfig | None = None,
        timeout: float = 30.0,
    ) -> None:
        super().__init__(config)
        self.pool = pool
        self.model = model
        self.api_version = api_version
        self.sample_rate = sample_rate
        self.voices = {k: v for k, v in (voices or {}).items() if v}
        self.speed = speed
        self.timeout = timeout
        self.volume = 1.0
        self._lookup_lock = threading.Lock()
        self.last_error = ""

    def _headers(self, key: ApiKey) -> dict[str, str]:
        return {"X-API-Key": key.reveal(), "Cartesia-Version": self.api_version}

    def is_available(self) -> bool:
        return self.pool.has_usable_key()

    def set_voice(self, voice_id: str, language: str = "ru") -> bool:
        if not voice_id or ":" in voice_id:  # «fish:…» is a voice of another provider
            return False
        self.voices[language] = voice_id
        return True

    def set_rate(self, rate: int) -> bool:
        """Map words-per-minute style rate to Cartesia speed presets."""
        self.speed = "slow" if rate < 130 else "fast" if rate > 190 else "normal"
        return True

    def get_voices(self, language: str = "") -> list[dict[str, str]]:
        query = f"?limit=100&language={language}" if language else "?limit=100"

        def _get(key: ApiKey) -> Any:
            return _Res(get_json(f"{BASE_URL}/voices{query}", timeout=20.0, headers=self._headers(key)))

        try:
            data = self.pool.call(_get).data  # type: ignore[attr-defined]
        except ProviderError as exc:
            self.last_error = str(exc)[:160]
            return []
        return [
            {"id": str(v.get("id")), "name": str(v.get("name")), "language": str(v.get("language", ""))}
            for v in data.get("data", [])
        ]

    def voice_for(self, language: str) -> str:
        """The voice of the language Jarvis speaks reads everything: sonic-3 knows many languages, and a
        foreign word in an answer must not bring in somebody else's voice."""
        spoken = str(getattr(self._config, "language", "") or "")
        if self.voices.get(spoken):
            return self.voices[spoken]
        if language in self.voices:
            return self.voices[language]
        with self._lookup_lock:
            if language in self.voices:
                return self.voices[language]
            found = self.get_voices(language)
            if found:
                self.voices[language] = found[0]["id"]
                return self.voices[language]
        # Last resort: any configured voice (sonic-3 is multilingual).
        return next(iter(self.voices.values()), "")

    def _language_of(self, text: str) -> str:
        spoken = str(getattr(self._config, "language", "") or "")
        return detect_language(text, "es" if spoken == "es" else "en")

    def synthesize(self, text: str, **kwargs: Any) -> TTSResult:
        """Synthesize one chunk (callers split long text first)."""
        if not text or not text.strip():
            return TTSResult(success=False, error="empty text")
        language = str(kwargs.get("language") or "") or self._language_of(text)
        voice = str(kwargs.get("voice_id") or "")
        if not voice or ":" in voice:
            voice = self.voice_for(language)
        if not voice:
            return TTSResult(success=False, error=f"no Cartesia voice for '{language}'")
        payload: dict[str, Any] = {
            "model_id": self.model,
            "transcript": text,
            "voice": {"mode": "id", "id": voice},
            "language": language,
            "output_format": {
                "container": "wav",
                "encoding": "pcm_s16le",
                "sample_rate": self.sample_rate,
            },
        }
        if self.speed != "normal":
            payload["speed"] = self.speed

        def _send(key: ApiKey) -> Any:
            return post_json_for_bytes(
                f"{BASE_URL}/tts/bytes", payload, timeout=self.timeout, headers=self._headers(key)
            )

        try:
            result = self.pool.call(_send)
        except ProviderError as exc:
            self.last_error = f"{type(exc).__name__}: {str(exc)[:120]}"
            raise
        audio = result.body  # type: ignore[attr-defined]
        if audio[:4] == b"RIFF":
            audio = normalize_wav(audio)
        if audio[:4] != b"RIFF":
            raise ProviderError(f"Cartesia returned non-WAV data ({len(audio)} bytes)")
        self.last_error = ""
        return TTSResult(success=True, audio_data=audio, duration=wav_duration(audio))


class _Res:
    __slots__ = ("data",)

    def __init__(self, data: dict[str, Any]) -> None:
        self.data = data
