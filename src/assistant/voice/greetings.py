"""What Jarvis says when he is called: «Добрый вечер, сэр. Чем могу быть полезен?»

A greeting is put together from parts. The first call in a part of the day gets
a hail and a second phrase (of the manner of speaking or of the interface style);
the next ones get one short answer. Every part is a recording of its own, made
once and kept on the disk, so combinations cost nothing and sound at once. What
is not recorded yet is never waited for: then Jarvis simply listens.
"""
from __future__ import annotations

import hashlib
import logging
import random
import threading
import time
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from assistant.i18n import tr
from assistant.voice.config import AudioConfig
from assistant.voice.player import wav_to_pcm
from assistant.voice.wav import pcm_to_wav

logger = logging.getLogger(__name__)

CUSTOM_MAX, CUSTOM_CHARS = 12, 120
#: After such a pause he greets in full again, s.
LONG_PAUSE_S = 2 * 3600
GAP_S = 0.12
CACHE_FILES = 300
RETRY_S = 60

#: {0} is the address: «, сэр» or nothing.
MORNING, DAY, EVENING = "Доброе утро{0}.", "Добрый день{0}.", "Добрый вечер{0}."

#: (tone, address) -> hails at any time, second phrases, short answers.
MANNER: dict[tuple[str, str], tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]] = {
    ("friendly", "ty"): (("Привет{0}!", "Рад тебя слышать{0}!"), ("Чем помочь?", "Чем займёмся?", "Я готов."),
                         ("Да{0}?", "Слушаю{0}.", "Я здесь{0}.")),
    ("friendly", "vy"): (("Здравствуйте{0}!", "Рад вас слышать{0}!"), ("Чем помочь?", "Чем займёмся?", "Я готов."),
                         ("Да{0}?", "Слушаю вас{0}.", "Я здесь{0}.")),
    ("business", "ty"): (("Здравствуй{0}.",), ("Какая задача?", "Готов к работе.", "С чего начнём?"),
                         ("Слушаю{0}.", "На связи{0}.", "Да{0}.")),
    ("business", "vy"): (("Здравствуйте{0}.",), ("Чем могу быть полезен?", "Готов к работе.", "Какие будут задачи?"),
                         ("Слушаю вас{0}.", "На связи{0}.", "Да{0}.")),
    ("butler", "ty"): (("С возвращением{0}.",), ("Чем могу услужить?", "Всё готово.", "Жду распоряжений."),
                       ("Да{0}?", "Я весь внимание{0}.", "К твоим услугам{0}.")),
    ("butler", "vy"): (("С возвращением{0}.",), ("Чем могу услужить?", "Всё готово.", "Жду распоряжений."),
                       ("Да{0}?", "Я весь внимание{0}.", "К вашим услугам{0}.")),
    ("casual", "ty"): (("Привет{0}!", "О, привет{0}!"), ("Что нужно?", "Что делаем?", "Ну что, погнали?"),
                       ("Ага{0}?", "Тут я{0}.", "Слушаю{0}.")),
    ("casual", "vy"): (("Приветствую{0}!",), ("Что нужно?", "Что делаем?", "Ну что, начнём?"),
                       ("Да{0}?", "Я тут{0}.", "Слушаю{0}.")),
}

#: Phrases of the built-in interface styles; a style pack brings its own (ui_web/packs.py).
STYLE_PHRASES: dict[str, tuple[str, ...]] = {
    "pixel": ("Уровень загружен.", "Готов к новому ходу.", "Игра началась."),
    "classic": ("Сфера зажглась.", "Связь ясная.", "Все системы в порядке."),
}


@dataclass(frozen=True)
class Greetings:
    """``[greetings]`` of the config."""

    enabled: bool = True
    builtin: bool = True
    custom: tuple[str, ...] = ()

    @classmethod
    def from_config(cls, raw: dict[str, Any] | None) -> Greetings:
        raw = dict(raw or {})
        lines = raw.get("custom") or ()
        if isinstance(lines, str):
            lines = lines.splitlines()
        clean = (" ".join(str(x).split())[:CUSTOM_CHARS] for x in lines)
        return cls(bool(raw.get("enabled", True)), bool(raw.get("builtin", True)),
                   tuple(dict.fromkeys(x for x in clean if x))[:CUSTOM_MAX])

    def to_dict(self) -> dict[str, Any]:
        return {**asdict(self), "custom": list(self.custom)}


@dataclass(frozen=True)
class Manner:
    """How he speaks right now: everything that changes the words or the sound."""

    tone: str = "friendly"
    address: str = "ty"
    sir: bool = False
    style: str = ""
    style_phrases: tuple[str, ...] = ()
    voice: str = ""
    lang: str = "ru"


@dataclass(frozen=True)
class Parts:
    hails: tuple[str, ...]
    seconds: tuple[str, ...]
    shorts: tuple[str, ...]

    def all(self) -> list[str]:
        return list(dict.fromkeys(self.shorts + self.hails + self.seconds))


def part_of_day(now: datetime) -> str:
    return "morning" if 5 <= now.hour < 12 else "day" if 12 <= now.hour < 18 else "evening" if now.hour >= 18 else "night"


def parts_for(manner: Manner, when: str | None = None) -> Parts:
    """The built-in parts; without ``when`` the hails of the whole day."""
    hails, seconds, shorts = MANNER.get((manner.tone, manner.address)) or MANNER["friendly", "ty"]
    timed = {"morning": (MORNING,), "day": (DAY,), "evening": (EVENING,), "night": ()}
    # «Доброе утро» twice as often as the others would be dull: one of several, like the rest.
    hails = (sum(timed.values(), ()) if when is None else timed[when]) + hails
    sir = tr(", сэр") if manner.sir else ""
    say = lambda texts: tuple(tr(t, sir) for t in texts)  # noqa: E731
    own = manner.style_phrases or say(STYLE_PHRASES.get(manner.style, ()))
    return Parts(say(hails), say(seconds) + own, say(shorts))


class Greeter:
    def __init__(self, synthesize: Callable[[str, str, str], bytes | None], manner: Callable[[], Manner],
                 options: Callable[[], Greetings], folder: Path) -> None:
        self._synthesize, self._manner, self._options, self.folder = synthesize, manner, options, folder
        self._memory: dict[str, bytes] = {}
        self._last: tuple[str, ...] = ()
        self._last_at = float("-inf")
        self._last_part = ""
        self._lock = threading.Lock()
        self._again = False
        self._worker: threading.Thread | None = None
        self._failed_at = float("-inf")

    # --- choosing ----------------------------------------------------------------

    def _candidates(self, full: bool, when: str | None) -> list[tuple[str, ...]]:
        options, manner = self._options(), self._manner()
        own = [(text,) for text in options.custom]
        if not options.builtin:
            return own
        parts = parts_for(manner, when)
        if full:
            made = [(hail, second) for hail in parts.hails for second in parts.seconds]
        else:
            made = [(text,) for text in parts.shorts]
        # The user's own ones are heard about every second time, however many there are of ours.
        return made + own * max(1, len(made) // len(own)) if own else made

    def choose(self, *, full: bool, when: str | None, ready: bool = True) -> tuple[str, ...]:
        found = self._candidates(full, when)
        if ready:
            found = [parts for parts in found if all(self._sound(p) for p in parts)]
        other = [parts for parts in found if parts != self._last]
        return random.choice(other or found) if found else ()

    def greet(self, now: datetime | None = None) -> tuple[str, bytes] | None:
        """The words and the sound for this call; None: nothing to say (or not recorded yet)."""
        if not self._options().enabled:
            return None
        when, clock = part_of_day(now or datetime.now()), time.monotonic()
        full = when != self._last_part or clock - self._last_at > LONG_PAUSE_S
        parts = self.choose(full=full, when=when) or (self.choose(full=False, when=when) if full else ())
        if not parts:
            self.warm()
            return None
        self._last, self._last_at, self._last_part = parts, clock, when
        return " ".join(parts), self._join(parts)

    def sample(self) -> tuple[str, bytes] | None:
        """For the settings: a full greeting, recorded now if it has to be."""
        parts = self.choose(full=True, when=part_of_day(datetime.now()), ready=False)
        if not parts or not all(self._sound(p) or self._record(p) for p in parts):
            return None
        self._last = parts
        return " ".join(parts), self._join(parts)

    def _join(self, parts: tuple[str, ...]) -> bytes:
        sounds = [wav_to_pcm(self._sound(p) or b"") for p in parts]
        rate = sounds[0][1]
        gap = b"\0\0" * int(rate * GAP_S)
        return pcm_to_wav(gap.join(pcm for pcm, r in sounds if r == rate), AudioConfig(sample_rate=rate, channels=1))

    # --- recordings --------------------------------------------------------------

    def _key(self, text: str) -> str:
        manner = self._manner()
        return hashlib.sha256(f"{manner.voice}|{manner.lang}|{text}".encode()).hexdigest()[:32]

    def _sound(self, text: str) -> bytes | None:
        key = self._key(text)
        if key not in self._memory:
            try:
                wav = (self.folder / f"{key}.wav").read_bytes()
            except OSError:
                return None
            if wav[:4] != b"RIFF":
                return None
            self._memory[key] = wav
        return self._memory[key]

    def _record(self, text: str) -> bool:
        manner, key = self._manner(), self._key(text)
        if not manner.voice:
            return False
        try:
            wav = self._synthesize(text, manner.voice, manner.lang)
        except Exception as exc:
            logger.info("greeting not recorded: %s", type(exc).__name__)
            return False
        if not wav or wav[:4] != b"RIFF":
            return False
        self._memory[key] = wav
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            part = self.folder / f"{key}.part"
            part.write_bytes(wav)
            part.replace(self.folder / f"{key}.wav")
            old = sorted(self.folder.glob("*.wav"), key=lambda p: p.stat().st_mtime)[:-CACHE_FILES]
            for path in old:
                path.unlink(missing_ok=True)
        except OSError:
            logger.debug("greeting not saved", exc_info=True)
        return True

    def warm(self) -> None:
        """Record in the background what the current voice and manner still lack."""
        with self._lock:
            if self._worker is not None and self._worker.is_alive():
                self._again = True
                return
            if time.monotonic() - self._failed_at < RETRY_S:
                return
            self._again = False
            self._worker = threading.Thread(target=self._warm, daemon=True, name="greetings")
            self._worker.start()

    def refresh(self) -> None:
        """The voice, the manner or the settings changed: try at once."""
        self._failed_at = float("-inf")
        self.warm()

    def _warm(self) -> None:
        while True:
            options = self._options()
            wanted = list(options.custom) + (parts_for(self._manner()).all() if options.builtin else [])
            for text in wanted if options.enabled else ():
                if self._again:
                    break
                if not self._sound(text) and not self._record(text):
                    self._failed_at = time.monotonic()  # no key, no network or the limit: later
                    break
            with self._lock:
                if not self._again:
                    self._worker = None
                    return
                self._again = False


__all__ = ["CUSTOM_CHARS", "CUSTOM_MAX", "Greeter", "Greetings", "Manner", "parts_for"]
