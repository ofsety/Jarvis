"""Text-to-Speech using pyttsx3.

A simple offline TTS provider for Windows using SAPI5 voices.
"""
from __future__ import annotations

import logging
import re
import threading
from typing import Any

from assistant.voice.base import TTSProvider, TTSResult

logger = logging.getLogger(__name__)


class Pyttsx3TTS(TTSProvider):
    """Text-to-Speech provider using pyttsx3 engine.

    Uses SAPI5 voices on Windows. Simple, offline, no API key needed.

    Does not implement streaming for voice output (per ARCHITECTURE.md
    section 18 — incremental sentence/chunk TTS is a future enhancement).
    """

    name = "pyttsx3"

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._engine = None
        self._voices: list[tuple[str, str]] = []
        self._voice_id: str | None = None
        self._voice_lang = str(getattr(self._config, "language", "") or "")
        self._stop_requested = False
        self._speaking_lock = threading.Lock()

    def stop(self) -> None:
        """Request the current utterance to stop (ARCHITECTURE.md section 28).

        pyttsx3/SAPI5 does not support interrupting an in-flight utterance, so
        the audio for the current sentence will finish. stop() stops the engine
        so that no queued text is spoken afterwards.
        """
        self._stop_requested = True
        engine = self._engine
        if engine is not None:
            try:
                engine.stop()
            except Exception as exc:
                logger.debug("pyttsx3 stop failed: %s", exc)

    def is_available(self) -> bool:
        """Check if pyttsx3 is installed and can initialize."""
        try:
            import pyttsx3  # noqa: F401
            self._init_engine()
            return self._voices != []
        except Exception as exc:
            logger.debug("pyttsx3 unavailable: %s", exc)
            return False

    def set_rate(self, rate: int) -> bool:
        """Set speaking rate in words per minute."""
        engine = self._get_engine()
        if engine is None:
            return False
        try:
            engine.setProperty("rate", int(rate))
            return True
        except Exception as exc:
            logger.warning("Failed to set rate %s: %s", rate, exc)
            return False

    def set_volume(self, volume: float) -> bool:
        """Set playback volume in range 0.0-1.0."""
        engine = self._get_engine()
        if engine is None:
            return False
        try:
            engine.setProperty("volume", max(0.0, min(1.0, float(volume))))
            return True
        except Exception as exc:
            logger.warning("Failed to set volume: %s", exc)
            return False

    def synthesize(self, text: str, **kwargs: Any) -> TTSResult:
        """Convert text to speech and play it.

        Splits the text into sentences so a long answer does not become an
        unskippable block, and so playback can be interrupted between chunks.
        Returns TTSResult(success=True) with a duration estimate.
        """
        if not text or not text.strip():
            return TTSResult(success=False, error="Empty text")

        engine = self._get_engine()
        if engine is None:
            return TTSResult(success=False, error="pyttsx3 engine unavailable")

        rate = kwargs.get("rate")
        if rate is not None:
            self.set_rate(rate)

        voice_id = kwargs.get("voice_id")
        lang = str(getattr(self._config, "language", "") or "")
        if voice_id:
            self.set_voice(str(voice_id))
        elif lang != self._voice_lang:  # the language was changed while Jarvis runs
            self._voice_lang = lang
            chosen = self._pick_voice_for_language(lang)
            if chosen:
                self.set_voice(chosen)

        self._stop_requested = False
        chunks = [c.strip() for c in re.split(r"(?<=[.!?])\s+", text) if c.strip()]
        if not chunks:
            chunks = [text.strip()]

        spoken_words = 0
        spoken_chars = 0

        try:
            for chunk in chunks:
                if self._stop_requested:
                    break
                with self._speaking_lock:
                    engine.say(chunk)
                    engine.runAndWait()
                spoken_words += len(chunk.split())
                spoken_chars += len(chunk)
        except Exception as exc:
            logger.error("pyttsx3 synthesis failed: %s", exc)
            return TTSResult(success=False, error=str(exc))

        if spoken_chars == 0:
            return TTSResult(success=False, error="No audio produced")

        # Rough duration estimate: ~14 characters per second for SAPI5 voices.
        duration = max(0.1, spoken_chars / 14.0)
        return TTSResult(success=True, audio_data=b"", duration=duration)

    # ------------------------------------------------------------------
    # internal helpers
    # ------------------------------------------------------------------

    def _init_engine(self) -> None:
        try:
            # SAPI5 is COM-based: worker threads (GUI voice replies) must
            # initialize COM or pyttsx3.init() silently fails / hangs.
            try:
                import pythoncom  # type: ignore[import]

                pythoncom.CoInitialize()
            except Exception:
                pass
            import pyttsx3

            engine = pyttsx3.init()
            voices = engine.getProperty("voices")
            self._voices = [
                (str(v.id), getattr(v, "name", getattr(v, "id", str(i))))
                for i, v in enumerate(voices or [])
            ]
            self._engine = engine

            # Sensible defaults
            engine.setProperty("volume", 1.0)

            rate = getattr(self._config, "speaking_rate", None) or 160
            try:
                engine.setProperty("rate", int(rate))
            except Exception:
                pass

            # Prefer an explicit voice, then a voice matching the configured
            # language, and only then the first available one. SAPI5 exposes the
            # locale inside the voice token id, e.g. "...\TTS_MS_RU-RU_IRINA_11.0".
            chosen: str | None = getattr(self._config, "voice_id", None)
            if not chosen:
                chosen = self._pick_voice_for_language(
                    getattr(self._config, "language", "auto")
                )
            if chosen:
                try:
                    engine.setProperty("voice", chosen)
                    self._voice_id = chosen
                except Exception:
                    logger.debug("Voice %r rejected by SAPI5", chosen)
        except Exception as exc:
            logger.warning("Failed to init pyttsx3 engine: %s", exc)
            self._engine = None
            self._voices = []
            self._voice_id = None

    def _pick_voice_for_language(self, language: str) -> str | None:
        """Choose a SAPI5 voice whose token id matches the requested language.

        ``language`` is an ISO-639-1 code such as ``"ru"``; ``"auto"`` (or an
        empty value) means "no preference", so the caller keeps the default
        SAPI5 voice.
        """
        if not self._voices:
            self._init_engine()

        lang = (language or "").strip().lower()
        if not lang or lang == "auto":
            return self._voices[0][0] if self._voices else None

        # Match the locale segment of the token, e.g. "RU-RU" for "ru".
        pattern = re.compile(rf"[-_]{re.escape(lang)}\b", re.IGNORECASE)
        for voice_id, _name in self._voices:
            if pattern.search(voice_id):
                return voice_id

        logger.info("No SAPI5 voice for language %r; using default", language)
        return self._voices[0][0] if self._voices else None

    def _get_engine(self):
        if self._engine is None:
            self._init_engine()
        return self._engine

    def get_voices(self) -> list[dict[str, str]]:
        """Return available SAPI5 voices."""
        self._init_engine()
        return [{"id": vid, "name": vname} for vid, vname in self._voices]

    def set_voice(self, voice_id: str) -> bool:
        """Select a specific SAPI5 voice by id."""
        engine = self._get_engine()
        if engine is None:
            return False
        try:
            engine.setProperty("voice", voice_id)
            self._voice_id = voice_id
            return True
        except Exception as exc:
            logger.warning("Failed to set voice %s: %s", voice_id, exc)
            return False

    def set_voice_for_language(self, language: str) -> bool:
        """Select the best SAPI5 voice for an ISO-639-1 language code.

        Unlike the engine bootstrap, this is safe to call on a fresh instance:
        the voice list is initialised on demand. Returns True when a voice was
        actually selected, False when the engine is unavailable.
        """
        voice_id = self._pick_voice_for_language(language)
        if not voice_id:
            return False
        return self.set_voice(voice_id)

    @property
    def current_voice(self) -> str | None:
        """Id of the voice currently selected in the engine.

        SAPI5's ``getProperty("voice")`` reports the system default rather than
        the voice that was last assigned, so the selection is tracked here and
        only falls back to the engine when nothing was chosen yet.
        """
        if self._voice_id:
            return self._voice_id
        engine = self._get_engine()
        if engine is None:
            return None
        try:
            value = engine.getProperty("voice")
        except Exception as exc:
            logger.debug("Could not read current voice: %s", exc)
            return None
        return str(value) if value else None