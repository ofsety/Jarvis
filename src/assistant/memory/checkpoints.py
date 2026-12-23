"""Checkpoint Manager: provider-independent snapshots of task state.

A checkpoint is plain data (JSON) assembled from the four memory layers. It
does not contain hidden reasoning of any model, only facts: what the user
asked, what was answered, what was done, what remains.
"""
from __future__ import annotations

import json
import logging
import uuid
from dataclasses import asdict, dataclass, field
from typing import Any

from assistant.i18n import tr
from assistant.memory.conversations import ConversationStore, now_iso
from assistant.memory.database import Database
from assistant.memory.journal import ExecutionJournal
from assistant.memory.projects import ProjectStore, TaskStore

logger = logging.getLogger(__name__)


@dataclass
class Checkpoint:
    conversation_id: str
    task_id: str | None = None
    reason: str = ""
    provider: str = ""
    summary: str = ""
    recent_messages: list[dict[str, Any]] = field(default_factory=list)
    last_user_request: str = ""
    last_assistant_reply: str = ""
    task_title: str = ""
    task_status: str = ""
    steps_done: list[str] = field(default_factory=list)
    steps_remaining: list[str] = field(default_factory=list)
    tool_results: list[str] = field(default_factory=list)
    unknown_actions: list[str] = field(default_factory=list)
    modified_files: list[str] = field(default_factory=list)
    project_state: str = ""
    next_action: str = ""
    id: str = ""
    created_at: str = ""

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False)

    @classmethod
    def from_json(cls, text: str) -> Checkpoint:
        data = json.loads(text)
        known = {f for f in cls.__dataclass_fields__}  # type: ignore[attr-defined]
        return cls(**{k: v for k, v in data.items() if k in known})

    def render_handoff(self) -> str:
        """Prompt block telling the next model where work stopped."""
        lines = [tr("СОСТОЯНИЕ РАБОТЫ (checkpoint; продолжай с этого места, не начинай заново):")]
        if self.provider:
            lines.append(tr("Предыдущая модель: {0} ({1}).", self.provider, self.reason or tr("переключение")))
        if self.task_title:
            lines.append(tr("Текущая задача: {0} [{1}]", self.task_title, self.task_status))
        if self.last_user_request:
            lines.append(tr("Последняя просьба пользователя: {0}", self.last_user_request))
        if self.last_assistant_reply:
            lines.append(tr("Последний ответ ассистента: {0}", self.last_assistant_reply[:600]))
        if self.steps_done:
            lines.append(tr("Уже выполнено:"))
            lines.extend(f"- {s}" for s in self.steps_done)
        if self.steps_remaining:
            lines.append(tr("Осталось сделать:"))
            lines.extend(f"- {s}" for s in self.steps_remaining)
        if self.tool_results:
            lines.append(tr("Выполненные действия (НЕ повторяй их):"))
            lines.extend(f"- {s}" for s in self.tool_results[-15:])
        if self.unknown_actions:
            lines.append(tr("Действия с неизвестным результатом (сначала проверь фактическое состояние):"))
            lines.extend(f"- {s}" for s in self.unknown_actions)
        if self.modified_files:
            lines.append(tr("Изменённые файлы: ") + ", ".join(self.modified_files[-20:]))
        if self.project_state:
            lines.append(self.project_state)
        if self.next_action:
            lines.append(tr("Следующее действие: {0}", self.next_action))
        return "\n".join(lines)


class CheckpointManager:
    def __init__(
        self,
        db: Database,
        conversations: ConversationStore,
        tasks: TaskStore,
        journal: ExecutionJournal,
        projects: ProjectStore,
        keep_per_conversation: int = 20,
    ) -> None:
        self._db = db
        self._conversations = conversations
        self._tasks = tasks
        self._journal = journal
        self._projects = projects
        self._keep = keep_per_conversation

    def build(self, conversation_id: str, *, task_id: str | None = None, reason: str = "",
              provider: str = "", recent: int = 8) -> Checkpoint:
        info = self._conversations.get(conversation_id)
        messages = self._conversations.messages(conversation_id)
        cp = Checkpoint(conversation_id=conversation_id, task_id=task_id, reason=reason, provider=provider)
        if info and not info.summary.is_empty:
            cp.summary = info.summary.render()
        cp.recent_messages = [
            {"role": m.role, "content": m.content[:2000],
             "tool_calls": [c.name for c in m.tool_calls]} for m in messages[-recent:]
        ]
        for m in reversed(messages):
            if not cp.last_user_request and m.role == "user":
                cp.last_user_request = m.content[:1000]
            if not cp.last_assistant_reply and m.role == "assistant" and m.content:
                cp.last_assistant_reply = m.content[:1000]
            if cp.last_user_request and cp.last_assistant_reply:
                break
        task = self._tasks.get(task_id) if task_id else None
        if task:
            cp.task_title = task.title
            cp.task_status = task.status
            cp.steps_done = [s.text for s in task.done_steps]
            cp.steps_remaining = [s.text for s in task.remaining_steps]
            cp.next_action = task.next_action
            for rec in self._journal.for_task(task.id):
                if rec.status == "unknown":
                    cp.unknown_actions.append(rec.short())
                elif rec.status in ("succeeded", "failed", "denied"):
                    cp.tool_results.append(rec.short())
            cp.modified_files = self._journal.modified_paths(task.id)
            if task.project_id:
                project = self._projects.get(task.project_id)
                if project:
                    cp.project_state = self._projects.render_state(project, limit=4)
        elif info and info.project_id:
            project = self._projects.get(info.project_id)
            if project:
                cp.project_state = self._projects.render_state(project, limit=4)
        return cp

    def save(self, cp: Checkpoint) -> Checkpoint:
        cp.id = cp.id or uuid.uuid4().hex[:12]
        cp.created_at = now_iso()
        self._db.execute(
            "INSERT INTO checkpoints (id, conversation_id, task_id, reason, provider, data, created_at) "
            "VALUES (?,?,?,?,?,?,?)",
            (cp.id, cp.conversation_id, cp.task_id, cp.reason, cp.provider, cp.to_json(), cp.created_at),
        )
        # Keep only the newest N per conversation.
        self._db.execute(
            "DELETE FROM checkpoints WHERE conversation_id=? AND id NOT IN "
            "(SELECT id FROM checkpoints WHERE conversation_id=? ORDER BY created_at DESC, rowid DESC LIMIT ?)",
            (cp.conversation_id, cp.conversation_id, self._keep),
        )
        self._db.commit()
        return cp

    def create(self, conversation_id: str, **kwargs: Any) -> Checkpoint:
        return self.save(self.build(conversation_id, **kwargs))

    def latest(self, conversation_id: str | None = None, task_id: str | None = None) -> Checkpoint | None:
        sql = "SELECT data FROM checkpoints"
        params: list[Any] = []
        if task_id:
            sql += " WHERE task_id=?"
            params.append(task_id)
        elif conversation_id:
            sql += " WHERE conversation_id=?"
            params.append(conversation_id)
        sql += " ORDER BY created_at DESC, rowid DESC LIMIT 1"
        row = self._db.execute(sql, params).fetchone()
        return Checkpoint.from_json(row["data"]) if row else None

    def list(self, conversation_id: str | None = None, limit: int = 50) -> list[Checkpoint]:
        sql = "SELECT data FROM checkpoints"
        params: list[Any] = []
        if conversation_id:
            sql += " WHERE conversation_id=?"
            params.append(conversation_id)
        sql += " ORDER BY created_at DESC, rowid DESC LIMIT ?"
        params.append(limit)
        return [Checkpoint.from_json(r["data"]) for r in self._db.execute(sql, params).fetchall()]
