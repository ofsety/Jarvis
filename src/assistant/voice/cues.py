"""Short sound cues: "I'm listening" and "done/cancelled".

Generated once as tiny WAV files (~10 KB) and played asynchronously with
winsound, so they never block the voice loop. Elsewhere they are no-ops.
"""
from __future__ import annotations

import io
import logging
import math
import struct
import sys
import wave
from pathlib import Path

logger = logging.getLogger(__name__)

CUES: dict[str, tuple[tuple[float, float], ...]] = {
    # (frequency Hz, duration s) segments
    "listen": ((660.0, 0.07), (990.0, 0.09)),
    "done": ((880.0, 0.07), (587.0, 0.09)),
}


def cue_dir() -> Path:
    return Path.home() / ".config" / "jarvis" / "sounds"


def render(segments: tuple[tuple[float, float], ...], rate: int = 22050, volume: float = 0.25) -> bytes:
    frames = bytearray()
    for freq, dur in segments:
        n = int(rate * dur)
        for i in range(n):
            fade = min(1.0, i / (rate * 0.01), (n - i) / (rate * 0.01))  # 10 ms fade in/out, no clicks
            frames += struct.pack("<h", int(32767 * volume * fade * math.sin(2 * math.pi * freq * i / rate)))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(bytes(frames))
    return buf.getvalue()


def cue_path(name: str) -> Path:
    path = cue_dir() / f"{name}.wav"
    if not path.is_file():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(render(CUES[name]))
    return path


def play_cue(name: str) -> None:
    if sys.platform != "win32" or name not in CUES:
        return
    try:
        import winsound

        winsound.PlaySound(str(cue_path(name)), winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
    except Exception as exc:  # sound is a nicety, never an error
        logger.debug("cue %s failed: %s", name, exc)
