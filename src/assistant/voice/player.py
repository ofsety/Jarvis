"""Interruptible WAV playback.

Windows: ``winsound.PlaySound`` from a temp file with ``SND_ASYNC`` and
``SND_PURGE`` to stop. Standard library only, and no PortAudio in the main
process (PortAudio segfaults on this machine, see voice/audio.py).
Other platforms fall back to :class:`AudioManager` playback.
"""
from __future__ import annotations

import logging
import os
import tempfile
import threading
import time

from assistant.voice.wav import wav_duration

logger = logging.getLogger(__name__)


class WavPlayer:
    def __init__(self) -> None:
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._playing = False
        self._path: str | None = None

    @property
    def is_playing(self) -> bool:
        return self._playing

    def play(self, wav: bytes, *, block: bool = True) -> bool:
        """Play ``wav``. Returns False when stopped early or on failure."""
        if not wav:
            return False
        if not block:
            threading.Thread(target=self.play, args=(wav,), daemon=True).start()
            return True
        self.stop()
        self._stop.clear()
        try:
            import winsound
        except ImportError:
            return self._play_fallback(wav)
        fd, path = tempfile.mkstemp(prefix="jarvis_tts_", suffix=".wav")
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(wav)
            with self._lock:
                self._path = path
                self._playing = True
            winsound.PlaySound(path, winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
            deadline = time.monotonic() + wav_duration(wav) + 0.25
            while time.monotonic() < deadline:
                if self._stop.wait(0.05):
                    winsound.PlaySound(None, winsound.SND_PURGE)
                    return False
            return True
        except Exception as exc:
            logger.warning("Playback failed: %s", exc)
            return False
        finally:
            with self._lock:
                self._playing = False
                self._path = None
            try:
                os.unlink(path)
            except OSError:
                pass

    def _play_fallback(self, wav: bytes) -> bool:  # pragma: no cover - non-Windows
        from assistant.voice.audio import AudioManager

        self._playing = True
        try:
            AudioManager().play(wav[44:], blocking=True)
            return True
        finally:
            self._playing = False

    def stop(self) -> None:
        self._stop.set()
        try:
            import winsound

            if self._playing:
                winsound.PlaySound(None, winsound.SND_PURGE)
        except Exception:
            pass


def wav_to_pcm(wav: bytes) -> tuple[bytes, int]:
    """16-bit PCM WAV -> (mono PCM, sample rate)."""
    import io
    import wave

    import numpy as np

    with wave.open(io.BytesIO(wav)) as w:
        rate, channels, width = w.getframerate(), w.getnchannels(), w.getsampwidth()
        frames = w.readframes(w.getnframes())
    if width != 2:
        raise ValueError(f"only 16-bit WAV can be played through the listener (got {8 * width}-bit)")
    if channels > 1:
        audio = np.frombuffer(frames, dtype=np.int16).reshape(-1, channels).mean(axis=1)
        frames = audio.astype(np.int16).tobytes()
    return frames, rate


class ListenerPlayer:
    """Plays through the microphone child (see voice/echo.py), queued.

    The child knows exactly what it plays, so it can cancel the echo and let
    the user interrupt by just talking. ``enqueue`` returns at once (the next
    sentence is synthesized while this one plays: no gaps); ``wait`` blocks
    until everything queued was played or playback was stopped.
    """

    def __init__(self, listener) -> None:  # type: ignore[no-untyped-def]
        self.listener = listener
        self._lock = threading.Lock()
        self._pending: dict[int, tuple[threading.Event, float]] = {}
        self._next = 1
        self._stopped = threading.Event()

    @property
    def is_playing(self) -> bool:
        with self._lock:
            return bool(self._pending)

    def enqueue(self, wav: bytes) -> int:
        pcm, rate = wav_to_pcm(wav)
        with self._lock:
            play_id = self._next
            self._next += 1
            self._pending[play_id] = (threading.Event(), len(pcm) / 2 / max(1, rate))
        self._stopped.clear()
        self.listener.play(play_id, pcm, rate)
        return play_id

    def wait(self, timeout_extra: float = 3.0) -> bool:
        """True if all queued audio played to the end."""
        with self._lock:
            items = list(self._pending.items())
        deadline = time.monotonic() + sum(d for _, (_, d) in items) + timeout_extra
        for play_id, (done, _dur) in items:
            while not done.wait(0.05):
                if self._stopped.is_set():
                    return False
                if time.monotonic() > deadline:  # the child died or lost the audio
                    logger.warning("playback %d: no confirmation from the listener", play_id)
                    self._forget_all()
                    return False
        return not self._stopped.is_set()

    def play(self, wav: bytes, *, block: bool = True) -> bool:
        self.enqueue(wav)
        return self.wait() if block else True

    def stop(self) -> None:
        self._stopped.set()
        self.listener.stop_play()
        self._forget_all()

    def on_event(self, ev: tuple) -> None:
        """Feed listener events: ("play_done", id, completed)."""
        if ev[0] != "play_done":
            return
        with self._lock:
            item = self._pending.pop(int(ev[1]), None)
        if item is not None:
            if not ev[2]:
                self._stopped.set()
            item[0].set()

    def _forget_all(self) -> None:
        with self._lock:
            items = list(self._pending.values())
            self._pending.clear()
        for done, _ in items:
            done.set()
