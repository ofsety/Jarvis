"""Fish Audio text-to-speech: voices from the fish.audio library, played while they are made.

``POST https://api.fish.audio/v1/tts`` sends the sound as it is generated.
Measured on 2027-01-01 with ``s2.1-pro-free`` and ``latency: low``: the first
sound after ~0.4 s, a 12 s answer complete after 3.4 s; waiting for the whole
clip would be 1-4 s of silence. So with ``on_audio`` the pieces go to the
player at once.

Only models whose name ends in ``-free`` are called unless ``policy.allow_paid``
is on. A voice of Fish speaks for a language only when the user chose it
(``tts.choice``); otherwise the next provider of the chain does.
"""
from __future__ import annotations

import logging
import threading
from typing import Any

from assistant.config.secrets import ApiKey
from assistant.llm.base import PaidEndpointBlocked, ProviderError
from assistant.llm.http import get_json, open_json_stream, read_piece
from assistant.llm.keypool import KeyPool
from assistant.voice.base import TTSProvider, TTSResult
from assistant.voice.config import AudioConfig, SpeechConfig
from assistant.voice.wav import pcm_to_wav

logger = logging.getLogger(__name__)

BASE_URL = "https://api.fish.audio"
#: Voice ids of Fish carry this mark everywhere outside this module.
PREFIX = "fish:"
#: The player works in steps of 80 ms: pieces of whole steps join without a gap.
STEP_S = 0.08
FIRST_STEPS, NEXT_STEPS = 4, 6


class FishTTS(TTSProvider):
    name = "fish"
    streams = True

    def __init__(
        self,
        pool: KeyPool,
        *,
        model: str = "s2.1-pro-free",
        latency: str = "low",
        sample_rate: int = 24000,
        voices: list[str] | None = None,
        choice: dict[str, str] | None = None,
        allow_paid: bool = False,
        config: SpeechConfig | None = None,
        timeout: float = 6.0,
    ) -> None:
        super().__init__(config)
        self.pool = pool
        self.model = model
        self.latency = latency
        self.sample_rate = sample_rate
        #: Ids from the library offered in the list of voices.
        self.library = [str(v).removeprefix(PREFIX) for v in voices or [] if v]
        #: Language of Jarvis -> "fish:<id>".
        self.choice = {k: v for k, v in (choice or {}).items() if str(v).startswith(PREFIX)}
        self.allow_paid = allow_paid
        self.timeout = timeout
        self._names: dict[str, str] = {}
        self._lock = threading.Lock()
        self.last_error = ""

    @staticmethod
    def _headers(key: ApiKey) -> dict[str, str]:
        return {"Authorization": f"Bearer {key.reveal()}"}

    def is_available(self) -> bool:
        return self.pool.has_usable_key()

    def voice_for(self, language: str) -> str:
        return self.choice.get(language, "")

    def set_voice(self, voice_id: str, language: str = "ru") -> bool:
        """Any other voice than one of Fish hands the language over to the next provider."""
        if voice_id.startswith(PREFIX):
            self.choice[language] = voice_id
            return True
        self.choice.pop(language, None)
        return False

    def get_voices(self, language: str = "") -> list[dict[str, str]]:
        """The voices of the library from the settings: they speak every language."""
        if not self.pool.has_keys:
            return []
        return [{"id": PREFIX + v, "name": f"{self._name_of(v)} - Fish Audio", "language": language}
                for v in self.library]

    def _name_of(self, voice: str) -> str:
        with self._lock:
            if voice in self._names:
                return self._names[voice]

        def _get(key: ApiKey) -> Any:
            return _Info(get_json(f"{BASE_URL}/model/{voice}", timeout=10.0, headers=self._headers(key)))

        try:
            title = str(self.pool.call(_get).data.get("title") or "").strip()  # type: ignore[attr-defined]
        except ProviderError as exc:
            self.last_error = str(exc)[:160]
            return voice[:8]
        title = title[:1].upper() + title[1:]
        with self._lock:
            self._names[voice] = title or voice[:8]
        return self._names[voice]

    def synthesize(self, text: str, **kwargs: Any) -> TTSResult:
        """One chunk. ``on_audio(wav) -> bool`` gets the pieces as they come; False stops the download."""
        if not text or not text.strip():
            return TTSResult(success=False, error="empty text")
        asked = str(kwargs.get("voice_id") or "")
        voice = asked or self.voice_for(str(getattr(self._config, "language", "") or ""))
        if not voice.startswith(PREFIX):
            return TTSResult(success=False, error="no Fish voice chosen")
        if not self.allow_paid and not self.model.endswith("-free"):
            raise PaidEndpointBlocked(f"fish model {self.model} is paid")
        payload = {"text": text, "reference_id": voice.removeprefix(PREFIX), "format": "pcm",
                   "sample_rate": self.sample_rate, "latency": self.latency}

        def _send(key: ApiKey) -> Any:
            return open_json_stream(f"{BASE_URL}/v1/tts", payload, timeout=self.timeout,
                                    headers={**self._headers(key), "model": self.model})

        try:
            stream = self.pool.call(_send)
        except ProviderError as exc:
            self.last_error = f"{type(exc).__name__}: {str(exc)[:120]}"
            raise
        return self._receive(stream, kwargs.get("on_audio"))

    def _receive(self, stream: Any, on_audio: Any) -> TTSResult:
        audio = AudioConfig(sample_rate=self.sample_rate, channels=1)
        step = int(self.sample_rate * STEP_S) * 2
        total, want, rest = 0, step * FIRST_STEPS, b""
        with stream:
            while True:
                try:
                    data = read_piece(stream)
                except ProviderError as exc:
                    self.last_error = str(exc)[:160]
                    if on_audio is None or not total:
                        raise
                    # A part was heard already: another voice must not say it all again.
                    logger.warning("Fish Audio broke off in the middle of a phrase: %s", exc)
                    break
                if not data:
                    break
                rest += data
                if on_audio is not None and len(rest) >= want:
                    cut = len(rest) - len(rest) % step
                    piece, rest = rest[:cut], rest[cut:]
                    total += cut
                    want = step * NEXT_STEPS
                    if not on_audio(pcm_to_wav(piece, audio)):
                        return TTSResult(success=True, duration=self._seconds(total))
        rest = rest[: len(rest) - len(rest) % 2]
        total += len(rest)
        if not total:
            raise ProviderError("Fish Audio returned no sound")
        self.last_error = ""
        if on_audio is None:
            return TTSResult(success=True, audio_data=pcm_to_wav(rest, audio), duration=self._seconds(total))
        if rest:
            on_audio(pcm_to_wav(rest, audio))
        return TTSResult(success=True, duration=self._seconds(total))

    def _seconds(self, size: int) -> float:
        return size / 2 / self.sample_rate


class _Info:
    __slots__ = ("data",)

    def __init__(self, data: dict[str, Any]) -> None:
        self.data = data
