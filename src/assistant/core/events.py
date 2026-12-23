"""Event bus + persisted activity feed.

Components publish facts (provider switch, API error, compaction, checkpoint,
task restore, tool call, key cooldown); the GUI subscribes. Events are also
written to the ``activity`` table so the Activity page shows history after a
restart. Subscribers run on the publishing thread: GUI code must marshal to
its own thread (the Qt bridge does this with a signal).
"""
from __future__ import annotations

from assistant.i18n import tr

import collections
import json
import logging
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable

logger = logging.getLogger(__name__)

#: Kinds shown on the Activity page.
KINDS = {
    "provider_switch": "Смена модели",
    "api_error": "Ошибка API",
    "key_status": "Статус ключа",
    "compaction": "Сжатие контекста",
    "checkpoint": "Снимок работы",
    "task_restored": "Восстановление задачи",
    "task_started": "Задача начата",
    "task_finished": "Задача завершена",
    "tool_call": "Инструмент",
    "duplicate_blocked": "Повтор заблокирован",
    "stt_fallback": "Запасное распознавание",
    "tts_fallback": "Запасной голос",
    "permission": "Разрешение",
    "info": "Инфо",
}


@dataclass(frozen=True)
class Event:
    kind: str
    message: str
    data: dict[str, Any] = field(default_factory=dict)
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat(timespec="seconds"))

    @property
    def title(self) -> str:
        return tr(KINDS.get(self.kind, self.kind))


Subscriber = Callable[[Event], None]


class EventBus:
    def __init__(self, db: Any | None = None, buffer: int = 500) -> None:
        self._db = db
        self._subs: list[Subscriber] = []
        self._lock = threading.Lock()
        self._recent: collections.deque[Event] = collections.deque(maxlen=buffer)

    def subscribe(self, fn: Subscriber) -> Callable[[], None]:
        with self._lock:
            self._subs.append(fn)

        def _unsubscribe() -> None:
            with self._lock:
                if fn in self._subs:
                    self._subs.remove(fn)

        return _unsubscribe

    def publish(self, kind: str, message: str = "", data: dict[str, Any] | None = None) -> Event:
        event = Event(kind, message, dict(data or {}))
        with self._lock:
            self._recent.append(event)
            subs = list(self._subs)
        if self._db is not None:
            try:
                self._db.execute(
                    "INSERT INTO activity (kind, message, data, created_at) VALUES (?,?,?,?)",
                    (kind, message, json.dumps(event.data, ensure_ascii=False, default=str), event.created_at),
                )
                self._db.commit()
            except Exception:
                logger.debug("activity persist failed", exc_info=True)
        for fn in subs:
            try:
                fn(event)
            except Exception:
                logger.debug("event subscriber failed", exc_info=True)
        return event

    def signal(self, kind: str, data: dict[str, Any] | None = None) -> Event:
        """A live-only event for indicators (``tool_done``): subscribers get it, history does not."""
        event = Event(kind, "", dict(data or {}))
        with self._lock:
            subs = list(self._subs)
        for fn in subs:
            try:
                fn(event)
            except Exception:
                logger.debug("event subscriber failed", exc_info=True)
        return event

    def callback(self, kind_prefix: str = "") -> Callable[[str, dict[str, object]], None]:
        """Adapter for components that report ``(kind, data)`` pairs."""
        def _cb(kind: str, data: dict[str, object]) -> None:
            label = data.get("label") or data.get("provider") or ""
            status = data.get("status") or data.get("error") or ""
            self.publish(kind, f"{kind_prefix}{label} {status}".strip(), dict(data))
        return _cb

    def recent(self, limit: int = 200) -> list[Event]:
        with self._lock:
            return list(self._recent)[-limit:]

    def history(self, limit: int = 300, kinds: tuple[str, ...] = ()) -> list[Event]:
        if self._db is None:
            return self.recent(limit)
        sql = "SELECT * FROM activity"
        params: list[Any] = []
        if kinds:
            sql += f" WHERE kind IN ({','.join('?' * len(kinds))})"
            params += list(kinds)
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(limit)
        out = []
        for r in self._db.execute(sql, params).fetchall():
            try:
                data = json.loads(r["data"] or "{}")
            except ValueError:
                data = {}
            out.append(Event(r["kind"], r["message"], data, r["created_at"]))
        return list(reversed(out))
