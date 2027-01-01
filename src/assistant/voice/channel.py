"""Voice channel: high-level voice input/output abstraction.

Provides a unified interface for voice interaction with the agent,
combining STT, TTS, and audio management.
"""
from __future__ import annotations

import logging
import threading
from typing import Any, Callable

from assistant.voice.audio import AudioManager
from assistant.voice.base import (
    STTProvider,
    TTSProvider,
    STTResult,
    TTSResult,
)
from assistant.voice.config import AudioConfig

logger = logging.getLogger(__name__)


class VoiceChannel:
    """High-level voice channel for agent interaction.

    Coordinates STT, TTS, and audio management for voice conversations.
    Supports interruption and continuous listening.
    """

    def __init__(
        self,
        stt: STTProvider,
        tts: TTSProvider,
        audio_config: AudioConfig | None = None,
    ) -> None:
        self._stt = stt
        self._tts = tts
        self._audio = AudioManager(audio_config)
        from assistant.voice.player import WavPlayer

        self._player = WavPlayer()
        self._listening = False
        self._speaking = False
        self._interrupt_event = threading.Event()
        self._on_text_received: Callable[[str], None] | None = None
        #: Settings shared with the speech providers (see create_voice_channel).
        self.speech: Any = None

    def set_player(self, player):  # type: ignore[no-untyped-def]
        """Swap the WAV player (hands-free plays through the listener). Returns the old one."""
        old, self._player = self._player, player
        return old

    @property
    def stt(self) -> STTProvider:
        return self._stt

    @property
    def tts(self) -> TTSProvider:
        return self._tts

    @property
    def audio(self) -> AudioManager:
        return self._audio

    @property
    def is_listening(self) -> bool:
        return self._listening

    @property
    def is_speaking(self) -> bool:
        return self._speaking

    def stop_speaking(self) -> None:
        """Interrupt playback now (barge-in / STOP button)."""
        self._interrupt_event.set()
        self._player.stop()
        stop = getattr(self._tts, "stop", None)
        if stop is not None:
            try:
                stop()
            except Exception:
                pass
        self._audio.stop()

    def speak(
        self,
        text: str,
        block: bool = True,
        **kwargs: Any,
    ) -> TTSResult:
        """Speak ``text`` sentence by sentence.

        Each chunk is synthesized and played before the next one, so the
        first words start quickly and :meth:`stop_speaking` takes effect
        between chunks (and immediately for WAV playback). Providers that
        return WAV (Cartesia) are played by :class:`WavPlayer`; providers
        that play by themselves (pyttsx3) return no audio.
        """
        if not text or not text.strip():
            return TTSResult(success=False, error="Nothing to speak")
        if not block:
            threading.Thread(target=self.speak, args=(text,), kwargs=kwargs, daemon=True).start()
            return TTSResult(success=True)

        from assistant.voice.cartesia_tts import split_for_speech
        from assistant.voice.speech_text import normalize_for_speech

        text = normalize_for_speech(text)  # «11°» → «одиннадцать градусов»
        self._interrupt_event.clear()
        self._speaking = True
        total = 0.0
        last: TTSResult | None = None
        player = self._player
        queued = hasattr(player, "enqueue")  # next sentence is synthesized while this one plays
        if queued and getattr(self._tts, "streams", False):
            kwargs = {**kwargs, "on_audio": self._play_piece}
        try:
            for chunk in split_for_speech(text) or [text.strip()]:
                if self._interrupt_event.is_set():
                    break
                last = self._tts.synthesize(chunk, **kwargs)
                if not last.success:
                    if queued:
                        player.wait()  # what was already queued is still said
                    return last
                total += last.duration
                data = last.audio_data or b""
                if self._interrupt_event.is_set():
                    break
                if data[:4] == b"RIFF" and queued:
                    player.enqueue(data)
                elif data[:4] == b"RIFF":
                    player.play(data, block=True)
                elif data:
                    self._audio.play(data, blocking=True)
            if queued and not self._interrupt_event.is_set():
                if not player.wait():
                    self._interrupt_event.set()
            return TTSResult(success=True, duration=total,
                             error="interrupted" if self._interrupt_event.is_set() else None)
        except Exception as exc:
            logger.error("Speech synthesis failed: %s", exc)
            return TTSResult(success=False, error=str(exc))
        finally:
            self._speaking = False

    def _play_piece(self, wav: bytes) -> bool:
        """A part of a phrase that is still being made. False: nobody listens any more."""
        if self._interrupt_event.is_set():
            return False
        self._player.enqueue(wav)
        if self._interrupt_event.is_set():  # stopped at this very moment
            self._player.stop()
            return False
        return True

    def play_wav(self, wav: bytes, block: bool = True) -> bool:
        """Play ready audio (a Telegram voice message) like speech: barge-in and
        «стоп» interrupt it, and with hands-free it goes through the echo
        canceller. No window is opened. True if it played to the end."""
        if not block:
            threading.Thread(target=self.play_wav, args=(wav,), daemon=True).start()
            return True
        self._interrupt_event.clear()
        self._speaking = True
        try:
            ok = self._player.play(wav, block=True)
            return bool(ok) and not self._interrupt_event.is_set()
        except Exception as exc:
            logger.error("Playback failed: %s", exc)
            return False
        finally:
            self._speaking = False

    def converse(self, text: str, **kwargs: Any) -> str:
        """Speak text and wait for the user to reply.

        Convenience helper for simple push-to-talk voice loops.

        Args:
            text: Prompt to speak
            **kwargs: Additional STT options

        Returns:
            The transcribed user response (empty string if nothing was heard)
        """
        self.speak(text, block=True)
        result = self.listen()
        return result.text

    def listen(self, duration: float | None = None,
               isolated: bool = False, stop_event=None,  # type: ignore[no-untyped-def]
               language: str | None = None) -> STTResult:
        """Listen and transcribe speech.

        Args:
            duration: Maximum recording duration in seconds
            isolated: record in a child process, so a native PortAudio
                segfault kills only the child and returns an error string
                instead of closing the whole app. The GUI always uses this.

        Returns:
            STTResult with transcribed text
        """
        self._listening = True
        try:
            if isolated:
                from assistant.voice.audio import record_isolated

                cfg = getattr(self._audio, "_config", None)
                audio_data, rec_error = record_isolated(config=cfg, duration=duration, stop_event=stop_event)
                if rec_error:
                    return STTResult(text="", error=rec_error)
            else:
                audio_data = self._audio.record(duration=duration)
            if not audio_data:
                # Distinguish "no bytes" (mic muted/missing) from silence.
                return STTResult(text="", error="no audio captured (mic muted?)")
            stt_result = (self._stt.transcribe(audio_data, language=language) if language
                          else self._stt.transcribe(audio_data))
            if not stt_result.text.strip() and not stt_result.error:
                stt_result.error = "STT heard audio but returned no text"
            return stt_result
        finally:
            self._listening = False

    def listen_until_silence(self, timeout: float = 30.0) -> STTResult:
        """Listen until silence is detected.

        Args:
            timeout: Maximum recording duration

        Returns:
            STTResult with transcribed text
        """
        self._listening = True
        try:
            audio_data = self._audio.record_until_silence(timeout=timeout)
            if not audio_data:
                return STTResult(text="")
            return self._stt.transcribe(audio_data)
        finally:
            self._listening = False

    def start_continuous_listening(
        self,
        callback: Callable[[str], None],
    ) -> None:
        """Start continuous listening in background.

        Args:
            callback: Called with transcribed text when speech is detected
        """
        self._on_text_received = callback
        self._listening = True

        def _listen_loop() -> None:
            while self._listening and not self._interrupt_event.is_set():
                try:
                    result = self.listen_until_silence(timeout=60.0)
                    if result.text and self._on_text_received:
                        self._on_text_received(result.text)
                except Exception as exc:
                    logger.error("Listening error: %s", exc)

        thread = threading.Thread(target=_listen_loop, daemon=True)
        thread.start()

    def stop_listening(self) -> None:
        """Stop continuous listening."""
        self._listening = False
        self._interrupt_event.set()
        self._audio.stop()

    def __repr__(self) -> str:
        return (
            f"<VoiceChannel stt={self._stt.name} tts={self._tts.name} "
            f"listening={self._listening} speaking={self._speaking}>"
        )