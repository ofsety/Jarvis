"""Voice messages recorded by Jarvis: PCM -> OGG/Opus file + waveform.

The microphone belongs to the listener child (see wakeword.py), so a voice
message is recorded there like a long phrase (HandsFreeLoop.record) and
sent through Telethon as a real voice note: Telegram shows it with a
waveform and plays it like one recorded in the app.

Recordings wait in :class:`VoiceNoteStore` (a temp folder) between the
"record" and the "send" tool calls; a sent or expired one is deleted.
"""
from __future__ import annotations

import tempfile
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

SAMPLE_RATE = 16000
#: The end-of-phrase pause of the recording that is cut off (keep a little).
KEEP_TAIL_S = 0.4
MIN_SECONDS = 0.6


def trim_silence(pcm: bytes, rate: int = SAMPLE_RATE, threshold: int = 300) -> bytes:
    """Drop the silence before the first and after the last loud 20 ms block."""
    import numpy as np

    x = np.frombuffer(pcm, dtype=np.int16)
    block = rate // 50
    if len(x) < block:
        return pcm
    n = len(x) // block
    rms = np.sqrt(np.mean(x[: n * block].reshape(n, block).astype(np.float32) ** 2, axis=1))
    loud = np.nonzero(rms > threshold)[0]
    if not len(loud):
        return b""
    keep = int(KEEP_TAIL_S * rate)
    start = max(0, loud[0] * block - keep // 2)
    end = min(len(x), (loud[-1] + 1) * block + keep)
    return x[start:end].tobytes()


def waveform(pcm: bytes, points: int = 100) -> bytes:
    """Telegram's waveform: ``points`` values 0..31 (loudness envelope)."""
    import numpy as np

    x = np.abs(np.frombuffer(pcm, dtype=np.int16).astype(np.float32))
    if not len(x):
        return bytes(points)
    chunks = np.array_split(x, points)
    env = np.array([c.max() if len(c) else 0.0 for c in chunks])
    peak = env.max() or 1.0
    return bytes(int(v) for v in np.clip(env / peak * 31, 0, 31))


def encode_ogg_opus(pcm: bytes, path: Path, rate: int = SAMPLE_RATE) -> None:
    import numpy as np
    import soundfile as sf

    sf.write(str(path), np.frombuffer(pcm, dtype=np.int16), rate, format="OGG", subtype="OPUS")


@dataclass
class VoiceNote:
    id: str
    path: Path
    seconds: float
    waveform: bytes
    transcript: str
    recipient: str
    created: float


class VoiceNoteStore:
    TTL_S = 1800.0

    def __init__(self, folder: Path | None = None) -> None:
        self.folder = folder or Path(tempfile.gettempdir()) / "jarvis-voice-notes"
        self._notes: dict[str, VoiceNote] = {}
        self._lock = threading.Lock()

    def add(self, pcm: bytes, transcript: str, recipient: str, rate: int = SAMPLE_RATE) -> VoiceNote:
        self.cleanup()
        self.folder.mkdir(parents=True, exist_ok=True)
        note_id = uuid.uuid4().hex[:8]
        path = self.folder / f"voice-{note_id}.ogg"
        encode_ogg_opus(pcm, path, rate)
        note = VoiceNote(note_id, path, round(len(pcm) / 2 / rate, 1), waveform(pcm), transcript,
                         recipient, time.time())
        with self._lock:
            self._notes[note_id] = note
        return note

    def get(self, note_id: str) -> VoiceNote | None:
        with self._lock:
            note = self._notes.get(str(note_id).strip())
        if note is not None and not note.path.exists():
            return None
        return note

    def latest(self) -> VoiceNote | None:
        with self._lock:
            notes = sorted(self._notes.values(), key=lambda n: n.created)
        return notes[-1] if notes else None

    def discard(self, note_id: str) -> None:
        with self._lock:
            note = self._notes.pop(note_id, None)
        if note is not None:
            note.path.unlink(missing_ok=True)

    def cleanup(self) -> None:
        now = time.time()
        with self._lock:
            old = [n for n in self._notes.values() if now - n.created > self.TTL_S]
        for note in old:
            self.discard(note.id)
