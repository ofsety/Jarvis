"""Reminders and timers: «напомни через 20 минут», «таймер на 5 минут».

Kept in ``~/.config/jarvis/reminders.json`` so they survive a restart; a
reminder missed while the PC slept or Jarvis was closed fires on the next
start (if it is less than 12 hours late), marked as late. The scheduler
thread calls ``notify(reminder, late)``; the app speaks it and shows a tray
notification, or only the notification in «не беспокоить» mode.
"""
from __future__ import annotations

import json
import os
import logging
import threading
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable

from assistant.i18n import tr
from assistant.tools.base import Tool, ToolPermission, ToolResult

logger = logging.getLogger(__name__)

LATE_LIMIT = timedelta(hours=12)


def default_path() -> Path:
    override = os.environ.get("JARVIS_REMINDERS_FILE")
    return Path(override) if override else Path.home() / ".config" / "jarvis" / "reminders.json"


@dataclass
class Reminder:
    id: str
    text: str
    due: str  # local time, ISO, seconds precision
    kind: str = "reminder"  # reminder | timer
    created: str = ""

    @property
    def due_dt(self) -> datetime:
        return datetime.fromisoformat(self.due)


class ReminderStore:
    def __init__(self, path: Path | None = None, now: Callable[[], datetime] | None = None) -> None:
        self.path = path or default_path()
        self.now = now or datetime.now
        self._lock = threading.Lock()
        self._items: list[Reminder] = self._load()
        self.changed = threading.Event()

    def _load(self) -> list[Reminder]:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            return [Reminder(**r) for r in raw]
        except (OSError, ValueError, TypeError):
            return []

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps([asdict(r) for r in self._items], ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(self.path)

    def add(self, text: str, due: datetime, kind: str = "reminder") -> Reminder:
        item = Reminder(uuid.uuid4().hex[:6], text.strip() or tr("Напоминание"), due.replace(microsecond=0).isoformat(),
                        kind, self.now().replace(microsecond=0).isoformat())
        with self._lock:
            self._items.append(item)
            self._items.sort(key=lambda r: r.due)
            self._save()
        self.changed.set()
        return item

    def list(self) -> list[Reminder]:
        with self._lock:
            return list(self._items)

    def cancel(self, ref: str) -> list[Reminder]:
        ref = ref.strip().lower()
        with self._lock:
            if ref in ("all", "все", "всё", "todos", "todas", "todo"):
                gone, self._items = self._items, []
            else:
                gone = [r for r in self._items if r.id == ref or (ref and ref in r.text.lower())]
                self._items = [r for r in self._items if r not in gone]
            self._save()
        self.changed.set()
        return gone

    def pop_due(self) -> list[tuple[Reminder, bool]]:
        """Reminders whose time has come: (reminder, late). Too old ones are dropped."""
        now = self.now()
        with self._lock:
            due = [r for r in self._items if r.due_dt <= now]
            if not due:
                return []
            self._items = [r for r in self._items if r not in due]
            self._save()
        return [(r, now - r.due_dt > timedelta(minutes=2)) for r in due if now - r.due_dt <= LATE_LIMIT]

    def next_due(self) -> datetime | None:
        with self._lock:
            return self._items[0].due_dt if self._items else None


class Scheduler:
    def __init__(self, store: ReminderStore, notify: Callable[[Reminder, bool], None]) -> None:
        self.store = store
        self.notify = notify
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, daemon=True, name="reminders")
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self.store.changed.set()

    def tick(self) -> int:
        fired = 0
        for reminder, late in self.store.pop_due():
            fired += 1
            try:
                self.notify(reminder, late)
            except Exception:
                logger.warning("reminder notify failed", exc_info=True)
        return fired

    def _loop(self) -> None:
        while not self._stop.is_set():
            self.tick()
            nxt = self.store.next_due()
            wait = 30.0 if nxt is None else max(0.2, min(30.0, (nxt - self.store.now()).total_seconds()))
            self.store.changed.wait(wait)  # a new reminder wakes the loop early
            self.store.changed.clear()


def spoken_due(due: datetime, now: datetime) -> str:
    if due.date() == now.date():
        day = tr("сегодня")
    elif due.date() == (now + timedelta(days=1)).date():
        day = tr("завтра")
    else:
        day = due.strftime("%d.%m")
    return tr("{0} в {1}", day, f'{due:%H:%M}')


class ReminderTool(Tool):
    name = "reminder"
    description = ("Напоминания и таймеры: action = add (text — о чём; in_minutes / in_seconds — через сколько, "
                   "или at — местное время ISO «2026-12-23T09:00»; kind = reminder | timer) | list | cancel (ref — "
                   "id, часть текста или all). Сейчас время узнай через get_time, если нужно.")
    permission = ToolPermission.SAFE
    parameters = {"type": "object", "properties": {
        "action": {"type": "string", "enum": ["add", "list", "cancel"]},
        "text": {"type": "string"}, "at": {"type": "string"},
        "in_minutes": {"type": "number"}, "in_seconds": {"type": "number"},
        "kind": {"type": "string", "enum": ["reminder", "timer"]}, "ref": {"type": "string"}},
        "required": []}

    def __init__(self, store: ReminderStore | None = None) -> None:
        self.store = store or ReminderStore()

    def short_answer(self, result: ToolResult) -> str:
        """For a small model, which might retell a new reminder wrongly."""
        d = result.data
        return tr("Готово. {0}: {1}.", d["text"] or tr("Напоминание"), d["when"]) if "due" in d else ""

    def execute(self, **kwargs: Any) -> ToolResult:
        # Small models forget the action: a time given means a new reminder.
        timed = any(kwargs.get(k) for k in ("at", "in_minutes", "in_seconds"))
        action = str(kwargs.get("action") or ("add" if timed else "list"))
        now = self.store.now()
        if action == "add":
            try:
                if kwargs.get("at"):
                    due = datetime.fromisoformat(str(kwargs["at"]).replace("Z", ""))
                    if due.tzinfo is not None:
                        due = due.astimezone().replace(tzinfo=None)
                else:
                    seconds = float(kwargs.get("in_seconds") or 0) + 60 * float(kwargs.get("in_minutes") or 0)
                    if seconds <= 0:
                        return ToolResult.failure(tr("Когда? Нужно at или in_minutes"), tool_name=self.name)
                    due = now + timedelta(seconds=seconds)
            except ValueError:
                return ToolResult.failure(tr("Не понял время (нужен формат 2026-12-23T09:00)"), tool_name=self.name)
            if due <= now:
                return ToolResult.failure(tr("Это время уже прошло"), tool_name=self.name)
            kind = str(kwargs.get("kind") or "reminder")
            item = self.store.add(str(kwargs.get("text") or (tr("Таймер") if kind == "timer" else "")), due, kind)
            return ToolResult.success(data={"id": item.id, "text": item.text, "when": spoken_due(due, now),
                                            "due": item.due, "kind": kind}, tool_name=self.name)
        if action == "list":
            return ToolResult.success(data={"reminders": [
                {"id": r.id, "text": r.text, "when": spoken_due(r.due_dt, now), "kind": r.kind}
                for r in self.store.list()]}, tool_name=self.name)
        if action == "cancel":
            gone = self.store.cancel(str(kwargs.get("ref") or ""))
            if not gone:
                return ToolResult.failure(tr("Такого напоминания нет"), tool_name=self.name)
            return ToolResult.success(data={"cancelled": [r.text for r in gone]}, tool_name=self.name)
        return ToolResult.failure(tr("Неизвестное действие {0}", action), tool_name=self.name)


def announcement(reminder: Reminder, late: bool) -> str:
    if reminder.kind == "timer":
        text = tr("{0}: время вышло.", reminder.text) if reminder.text not in ("", "Таймер", tr("Таймер")) else tr("Таймер: время вышло.")
    else:
        text = tr("Напоминаю: {0}.", reminder.text)
    if late:
        text += tr(" Это было на {0}, я напоминаю с опозданием.", f'{reminder.due_dt:%H:%M}')
    return text


def register_reminder_tools(registry: Any, session: Any = None) -> None:
    registry.register(ReminderTool())
