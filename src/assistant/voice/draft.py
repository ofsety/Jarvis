"""The text of a phrase while it is still being said.

Two sources, because neither is enough alone:

* Vosk (offline, already loaded for the wake word) gives words at once, but
  without punctuation and with mistakes;
* Whisper (Groq) hears the phrase so far at every short pause and replaces
  them. If nothing was said after the last pause, its text *is* the result:
  the phrase need not be recognized again, and the answer comes sooner.

:class:`DraftTap` runs in the microphone process and reports words and
pauses; :class:`Draft` lives in the main process and joins both.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from collections import deque
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any, Callable

logger = logging.getLogger(__name__)

#: Silence after which Whisper is asked, in frames of 80 ms (a phrase ends after ~11).
PAUSE_FRAMES = 4
#: The start of a phrase comes as several frames at once: no more than this many are decoded in one step of 80 ms.
CATCH_UP = 3
#: Quieter than speech but not silence: the last pause is not trusted then.
FAINT = 0.5
#: Groq allows 20 recordings a minute for free; the phrases themselves need some of them.
PER_MINUTE = 12
#: Captures whose text nobody needs to see.
SILENT_SOURCES = ("confirm", "voice_note")
#: Captures that the user ends himself: they are not given up for want of clear words.
PATIENT_SOURCES = (*SILENT_SOURCES, "edit", "ptt")


class DraftTap:
    """Microphone process: events ("words", part, text) and ("pause", part, pcm); ("settled", part) before the end."""

    def __init__(self, recognizer: Any, vad_threshold: float, is_name: Callable[[str], bool] = lambda w: False) -> None:
        self.rec = recognizer  # None: no offline model, pauses only
        self.is_name = is_name  # «Джарвис» itself is not a request yet
        self.threshold = vad_threshold
        self.reset()

    def reset(self) -> None:
        self.fed = 0
        self.part = 0
        self.said = ""
        self.shown = ""
        self.silence = 0
        self.fresh = False  # speech since the last pause
        self.clear = False  # a real word was heard: not a cough, a mumble or a fan
        if self.rec is not None:
            self.rec.Reset()

    def step(self, phrase: list[bytes], prob: float, events: list[tuple]) -> list[tuple]:
        """After every frame of a capture; ``events`` are those of the state machine."""
        out: list[tuple] = []
        ended = next((i for i, ev in enumerate(events) if ev[0] == "utterance"), None)
        if ended is not None:
            if self.part and not self.fresh and prob < self.threshold * FAINT:
                out.append(("settled", self.part))
            self.reset()
            return events[:ended] + out + events[ended:]
        if len(phrase) < self.fed:
            self.reset()  # another capture began
        if not phrase:
            return events
        new = phrase[self.fed:self.fed + CATCH_UP]
        if self.rec is not None and new:
            if self.rec.AcceptWaveform(b"".join(new)):
                self.said = f"{self.said} {json.loads(self.rec.Result()).get('text', '')}".strip()
                text = self.said
            else:
                text = f"{self.said} {json.loads(self.rec.PartialResult()).get('partial', '')}".strip()
            if text != self.shown:
                self.shown = text
                words = [w for w in text.split() if not self.is_name(w)]
                self.clear = self.clear or len(words) > 1 or any(len(w) > 2 for w in words)
                out.append(("words", self.part, text))
        if self.fed == 0 or prob >= self.threshold * FAINT:
            self.fresh = True
        self.fed += len(new)
        self.silence = 0 if prob >= self.threshold * FAINT else self.silence + 1
        if self.fresh and self.silence >= PAUSE_FRAMES and self.fed == len(phrase):
            self.part += 1
            self.fresh = False
            self.said = self.shown = ""
            if self.rec is not None:
                self.rec.Reset()
            out.append(("pause", self.part, b"".join(phrase)))
        return events + out


class Budget:
    """At most ``limit`` requests in any 60 seconds."""

    def __init__(self, limit: int = PER_MINUTE, clock: Callable[[], float] = time.monotonic) -> None:
        self.limit, self.clock = limit, clock
        self.at: deque[float] = deque()

    def take(self) -> bool:
        now = self.clock()
        while self.at and now - self.at[0] > 60:
            self.at.popleft()
        if len(self.at) >= self.limit:
            return False
        self.at.append(now)
        return True


class Draft:
    """One phrase in the main process. ``show(text)`` is called from any thread."""

    def __init__(self, transcribe: Callable[[bytes], str], show: Callable[[str], None], budget: Budget,
                 pool: ThreadPoolExecutor) -> None:
        self._transcribe, self._show = transcribe, show
        self._budget, self._pool = budget, pool
        self._lock = threading.Lock()
        self._words: dict[int, str] = {}
        self._good = (0, "")  # (part, text up to its pause)
        self._jobs: dict[int, Future[str]] = {}
        self.settled: Future[str] | None = None
        self.closed = False

    @property
    def text(self) -> str:
        with self._lock:
            part, good = self._good
            later = [w for p, w in sorted(self._words.items()) if p >= part and w]
        return " ".join([good, *later]).strip()

    def words(self, part: int, text: str) -> None:
        with self._lock:
            self._words[part] = text
        self._changed()

    def pause(self, part: int, pcm: bytes) -> None:
        if not self._budget.take():
            return
        job = self._pool.submit(self._transcribe, pcm)
        self._jobs[part] = job
        job.add_done_callback(lambda done: self._heard(part, done))

    def settle(self, part: int) -> None:
        """Nothing was said after this pause: its text is the whole phrase."""
        self.settled = self._jobs.get(part)

    def _heard(self, part: int, job: Future[str]) -> None:
        if job.cancelled() or job.exception() is not None:
            logger.info("draft not recognized: %s", "cancelled" if job.cancelled() else job.exception())
            return
        with self._lock:
            if part <= self._good[0] or not job.result():
                return
            self._good = (part, job.result())
        self._changed()

    def _changed(self) -> None:
        if not self.closed:
            self._show(self.text)


__all__ = ["Budget", "Draft", "DraftTap", "PATIENT_SOURCES", "SILENT_SOURCES"]
