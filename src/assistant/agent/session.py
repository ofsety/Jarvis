"""Session: the four memory layers + checkpoints for one running assistant.

The session is provider-agnostic. :class:`AgentCore` asks it for the prompt
context of a specific model, records every message and tool call in it, and
tells it when the model changed; the session then adds a handoff block so
the next model continues instead of starting over.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field

from assistant.core.events import EventBus
from assistant.i18n import tr
from assistant.llm.base import Message
from assistant.memory.checkpoints import Checkpoint, CheckpointManager
from assistant.memory.contacts import Contact, ContactStore
from assistant.memory.conversations import ConversationStore, ConversationSummary, now_iso
from assistant.memory.database import Database
from assistant.memory.journal import ExecutionJournal
from assistant.memory.manager import MemoryManager
from assistant.memory.models import MemoryEntry, MemoryType
from assistant.memory.projects import ProjectStore, Task, TaskStore

logger = logging.getLogger(__name__)

#: Long-term memory types always included (standing instructions & style).
ALWAYS_TYPES = (MemoryType.INSTRUCTION, MemoryType.STYLE, MemoryType.PREFERENCE)

_STOP = frozenset(
    """что как это для или если при она они его мне меня мой моя есть был была было
    будет можно нужно надо уже ещё еще тоже также the and for with that this from
    you your have what about please скажи сделай давай пожалуйста
    que como esto eso para una uno los las del con por pero más está son hay mis tus sus dime favor""".split()
)


def keywords(text: str, limit: int = 8) -> list[str]:
    words = []
    for raw in re.findall(r"[\w@.-]{3,}", (text or "").lower()):
        if raw in _STOP or raw in words:
            continue
        words.append(raw)
    return words[:limit]


@dataclass
class Session:
    db: Database
    events: EventBus
    memory: MemoryManager
    conversations: ConversationStore
    projects: ProjectStore
    tasks: TaskStore
    journal: ExecutionJournal
    checkpoints: CheckpointManager
    contacts: ContactStore
    system_prompt: str = ""
    conversation_id: str = ""
    task_id: str | None = None
    last_provider: str = ""
    switch_reason: str = ""
    memory_limit: int = 8
    memory_chars: int = 1500
    #: Where the current request came from: "text" (chat) or "voice" (spoken answer).
    channel: str = "text"
    _restored: Checkpoint | None = field(default=None, repr=False)

    @classmethod
    def open(cls, db: Database, events: EventBus | None = None, *, system_prompt: str = "",
             startup: bool = True) -> Session:
        events = events or EventBus(db)
        conversations = ConversationStore(db)
        projects = ProjectStore(db)
        tasks = TaskStore(db)
        journal = ExecutionJournal(db)
        session = cls(
            db=db, events=events, memory=MemoryManager(db), conversations=conversations,
            projects=projects, tasks=tasks, journal=journal,
            checkpoints=CheckpointManager(db, conversations, tasks, journal, projects),
            contacts=ContactStore(db), system_prompt=system_prompt,
        )
        if startup:
            unknown = journal.mark_unknown_on_startup()
            interrupted = tasks.mark_interrupted_on_startup()
            purged = session.memory.purge_expired()
            if unknown or interrupted:
                events.publish(
                    "info",
                    tr("После перезапуска: прерванных задач {0}, действий с неизвестным статусом {1}",
                       interrupted, unknown),
                    {"interrupted": interrupted, "unknown_actions": unknown, "expired_memories": purged},
                )
        return session

    # --- conversation ------------------------------------------------------

    def ensure_conversation(self) -> str:
        if not self.conversation_id or self.conversations.get(self.conversation_id) is None:
            self.conversation_id = self.conversations.create()
        return self.conversation_id

    def new_conversation(self) -> str:
        self.conversation_id = self.conversations.create()
        self.task_id = None
        self.last_provider = ""
        self.switch_reason = ""
        self._restored = None
        return self.conversation_id

    def open_conversation(self, conversation_id: str) -> bool:
        if self.conversations.get(conversation_id) is None:
            return False
        self.conversation_id = conversation_id
        open_tasks = self.tasks.open_tasks(conversation_id)
        self.task_id = open_tasks[0].id if open_tasks else None
        self.last_provider = ""
        return True

    def record(self, message: Message, *, model: str = "", important: bool = False) -> int:
        self.ensure_conversation()
        return self.conversations.append(self.conversation_id, message, model=model, important=important)

    def message_history(self) -> list[Message]:
        return [m.to_message() for m in self.conversations.messages(self.conversation_id)]

    # --- project -----------------------------------------------------------

    def resolve_project(self, text: str) -> None:
        project = self.projects.resolve(text)
        if project is None:
            return
        info = self.conversations.get(self.conversation_id)
        if info and info.project_id != project.id:
            self.conversations.set_project(self.conversation_id, project.id)
        if self.task_id:
            task = self.tasks.get(self.task_id)
            if task and not task.project_id:
                task.project_id = project.id
                self.tasks.save(task)

    def current_project_id(self) -> str | None:
        if self.task_id:
            task = self.tasks.get(self.task_id)
            if task and task.project_id:
                return task.project_id
        info = self.conversations.get(self.conversation_id) if self.conversation_id else None
        return info.project_id if info else None

    # --- tasks -------------------------------------------------------------

    def current_task(self) -> Task | None:
        return self.tasks.get(self.task_id) if self.task_id else None

    def start_task(self, title: str, request: str) -> Task:
        task = self.tasks.create(title, request=request, conversation_id=self.conversation_id,
                                 project_id=self.current_project_id())
        self.task_id = task.id
        self.events.publish("task_started", tr("Задача: {0}", task.title), {"task_id": task.id})
        return task

    def finish_task(self, status: str, result: str = "") -> None:
        if not self.task_id:
            return
        self.tasks.set_status(self.task_id, status, result[:2000])
        self.events.publish("task_finished", tr("Задача {0}", status), {"task_id": self.task_id, "status": status})
        if status in ("completed", "failed", "cancelled"):
            self.task_id = None

    # --- checkpoints & handoff --------------------------------------------

    def checkpoint(self, reason: str, provider: str = "") -> Checkpoint | None:
        if not self.conversation_id:
            return None
        try:
            cp = self.checkpoints.create(self.conversation_id, task_id=self.task_id, reason=reason,
                                         provider=provider or self.last_provider)
        except Exception:
            logger.warning("Checkpoint failed", exc_info=True)
            return None
        self.events.publish("checkpoint", f"Checkpoint: {reason}",
                            {"id": cp.id, "task_id": cp.task_id, "conversation": cp.conversation_id})
        return cp

    def note_provider_failure(self, provider: str, reason: str) -> None:
        """A model failed mid-task: save state so the next one can continue."""
        self.switch_reason = f"{provider}: {reason}"
        self.events.publish("provider_switch", tr("{0} недоступен ({1}), переключаюсь", provider, reason),
                            {"from": provider, "reason": reason, "task_id": self.task_id})
        self.checkpoint("provider_switch", provider=provider)

    def note_provider_used(self, provider: str) -> None:
        if self.last_provider and provider != self.last_provider:
            self.events.publish("provider_switch", tr("Продолжает {0} (было: {1})",
                                                      provider, self.last_provider),
                                {"from": self.last_provider, "to": provider, "task_id": self.task_id})
        self.last_provider = provider
        self.switch_reason = ""
        # The restored state has been delivered to a model that answered;
        # later turns use the regular task block, not a restore handoff.
        self._restored = None

    def log_usage(self, model: str, input_tokens: int = 0, output_tokens: int = 0) -> None:
        """One successful model request, for the usage chart."""
        try:
            self.db.execute(
                "INSERT INTO usage_log (created_at, model, input_tokens, output_tokens) VALUES (?,?,?,?)",
                (now_iso(), model, int(input_tokens), int(output_tokens)))
            self.db.commit()
        except Exception:
            logger.debug("usage log failed", exc_info=True)

    def restore_task(self, task_id: str) -> Task | None:
        task = self.tasks.get(task_id)
        if task is None:
            return None
        if task.conversation_id:
            self.conversation_id = task.conversation_id
        self.task_id = task.id
        task.status = "active"
        self.tasks.save(task)
        self._restored = self.checkpoints.latest(task_id=task.id)
        self.events.publish("task_restored", tr("Восстановлена задача: {0}", task.title),
                            {"task_id": task.id, "checkpoint": self._restored.id if self._restored else None})
        return task

    # --- prompt memory block ----------------------------------------------

    def _long_term(self, query: str) -> list[MemoryEntry]:
        """Standing instructions first, then what the request is about, then the
        rest by importance: a small memory is always known whole, so Jarvis does
        not ask what he was told before (``memory_chars`` caps the block)."""
        found: dict[str, MemoryEntry] = {}
        for mtype in ALWAYS_TYPES:
            for entry in self.memory.search(memory_type=mtype, limit=self.memory_limit, touch=False):
                found.setdefault(entry.entry_id, entry)
        for entry in self.memory.find(query, self.memory_limit, touch=False):
            found.setdefault(entry.entry_id, entry)
        for entry in self.memory.search(limit=self.memory_limit * 4, touch=False):
            found.setdefault(entry.entry_id, entry)
        return list(found.values())

    def people_in(self, text: str) -> list[Contact]:
        """Saved contacts named in ``text`` in any case: «чат с мамой» -> «Мама»."""
        from assistant.voice.speech_text import name_keys

        said: set[str] = set()
        for word in re.findall(r"[\w-]+", text):
            said |= name_keys(word)
        return [c for c in self.contacts.list()
                if (words := c.name.split()) and all(name_keys(w) & said for w in words)]

    def _people_block(self, query: str) -> str:
        """Contacts the talk is about: then no model has to remember to look them up."""
        recent = [query]
        if self.conversation_id:
            recent += [m.content for m in self.conversations.messages(self.conversation_id) if m.role == "user"][-3:]
        people = self.people_in(" ".join(recent))[:5]
        if not people:
            return ""
        return tr("УЖЕ СОХРАНЁННЫЕ КОНТАКТЫ ИЗ ЭТОГО РАЗГОВОРА (не спрашивай их ник заново):\n") + "\n".join(
            f"- {c.name}: {c.app} {c.username}" + (f" ({c.note})" if c.note else "") for c in people)

    def memory_block(self, provider_name: str, *, query: str = "",
                     summary: ConversationSummary | None = None) -> tuple[str, bool]:
        parts: list[str] = []
        try:
            entries = self._long_term(query)
        except Exception:
            logger.warning("memory lookup failed", exc_info=True)
            entries = []
        if entries:
            lines, used = [], 0
            for e in entries:
                line = f"- [{e.memory_type.value}] {e.content}"
                if used + len(line) > self.memory_chars:
                    continue  # a shorter one may still fit
                lines.append(line)
                used += len(line)
            parts.append(tr("ДОЛГОВРЕМЕННАЯ ПАМЯТЬ О ПОЛЬЗОВАТЕЛЕ, записей: {0} (если спросят, что ты помнишь, "
                            "назови все):\n", len(lines)) + "\n".join(lines))
        try:
            people = self._people_block(query)
        except Exception:
            logger.warning("contact lookup failed", exc_info=True)
            people = ""
        if people:
            parts.append(people)

        project_id = self.current_project_id()
        if project_id:
            project = self.projects.get(project_id)
            if project:
                parts.append(tr("ТЕКУЩИЙ ПРОЕКТ:\n") + self.projects.render_state(project, limit=5))

        if summary is not None and not summary.is_empty:
            parts.append(tr("СВОДКА РАННЕЙ ЧАСТИ РАЗГОВОРА (исходные сообщения в истории):\n") + summary.render())

        handoff = False
        task = self.current_task()
        switched = bool(self.switch_reason) or (bool(self.last_provider) and provider_name != self.last_provider)
        if task is not None and task.is_open:
            cp = self.checkpoints.build(self.conversation_id, task_id=task.id,
                                        reason=self.switch_reason or ("restore" if self._restored else ""),
                                        provider=self.last_provider if switched else "")
            if not switched and not self._restored:
                cp.provider = ""
                cp.last_assistant_reply = ""
            cp.summary = ""          # already above
            cp.recent_messages = []  # sent verbatim below
            cp.project_state = ""    # already above
            parts.append(cp.render_handoff())
            handoff = switched or self._restored is not None
        elif switched and self.last_provider:
            parts.append(tr("Примечание: разговор продолжается после смены модели (было: {0}). Учитывай "
                            "всю историю выше.",
                            self.last_provider))
            handoff = True
        return "\n\n".join(parts), handoff
