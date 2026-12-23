"""Layer 1 - Conversation Memory.

Every message is stored verbatim (including tool calls and tool results), so
the original history survives compaction and can be searched later. Older
parts of a conversation are additionally summarised into a structured
summary (:class:`ConversationSummary`); ``summary_upto`` marks the last
message ``seq`` the summary covers. Messages after it are sent to the model
in full.
"""
from __future__ import annotations

import json
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any

from assistant.i18n import tr
from assistant.llm.base import Message, ToolCall
from assistant.memory.database import Database


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class ConversationSummary:
    """Structured summary of the compacted part of a conversation."""

    topic: str = ""
    facts: list[str] = field(default_factory=list)
    instructions: list[str] = field(default_factory=list)
    decisions: list[str] = field(default_factory=list)
    constraints: list[str] = field(default_factory=list)
    open_tasks: list[str] = field(default_factory=list)
    next_actions: list[str] = field(default_factory=list)
    tool_results: list[str] = field(default_factory=list)
    narrative: str = ""

    LIST_FIELDS = (
        "facts", "instructions", "decisions", "constraints",
        "open_tasks", "next_actions", "tool_results",
    )

    @classmethod
    def from_json(cls, text: str) -> ConversationSummary:
        if not text:
            return cls()
        try:
            data = json.loads(text)
        except ValueError:
            return cls(narrative=text)
        if not isinstance(data, dict):
            return cls(narrative=str(data))
        out = cls(topic=str(data.get("topic", "")), narrative=str(data.get("narrative", "")))
        for name in cls.LIST_FIELDS:
            values = data.get(name) or []
            if isinstance(values, str):
                values = [values]
            setattr(out, name, [str(v) for v in values if str(v).strip()])
        return out

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False)

    @property
    def is_empty(self) -> bool:
        return not (self.topic or self.narrative or any(getattr(self, f) for f in self.LIST_FIELDS))

    def merge(self, newer: ConversationSummary, limit: int = 40) -> ConversationSummary:
        """Combine with a newer summary without dropping facts/decisions."""
        out = ConversationSummary(
            topic=newer.topic or self.topic,
            narrative=(self.narrative + "\n" + newer.narrative).strip()[-3000:],
        )
        for name in self.LIST_FIELDS:
            merged: list[str] = []
            for item in [*getattr(self, name), *getattr(newer, name)]:
                if item not in merged:
                    merged.append(item)
            setattr(out, name, merged[-limit:])
        # Tasks closed in the newer summary should not linger as open.
        return out

    def render(self) -> str:
        """Readable block for the model prompt."""
        titles = {
            "facts": tr("Факты"), "instructions": tr("Инструкции пользователя"),
            "decisions": tr("Принятые решения"), "constraints": tr("Ограничения"),
            "open_tasks": tr("Незавершённые задачи"), "next_actions": tr("Следующие действия"),
            "tool_results": tr("Важные результаты инструментов"),
        }
        lines: list[str] = []
        if self.topic:
            lines.append(tr("Тема: {0}", self.topic))
        if self.narrative:
            lines.append(tr("Кратко: {0}", self.narrative))
        for name in self.LIST_FIELDS:
            values = getattr(self, name)
            if values:
                lines.append(f"{titles[name]}:")
                lines.extend(f"- {v}" for v in values)
        return "\n".join(lines)


@dataclass
class StoredMessage:
    seq: int
    role: str
    content: str
    tool_calls: tuple[ToolCall, ...] = ()
    tool_call_id: str | None = None
    name: str | None = None
    model: str = ""
    important: bool = False
    created_at: str = ""

    def to_message(self) -> Message:
        return Message(
            role=self.role,
            content=self.content,
            tool_calls=self.tool_calls,
            tool_call_id=self.tool_call_id,
            name=self.name,
        )


@dataclass
class ConversationInfo:
    id: str
    title: str
    created_at: str
    updated_at: str
    message_count: int = 0
    summary: ConversationSummary = field(default_factory=ConversationSummary)
    summary_upto: int = 0
    project_id: str | None = None


def _calls_to_json(calls: tuple[ToolCall, ...]) -> str:
    if not calls:
        return ""
    return json.dumps(
        [{"id": c.id, "name": c.name, "arguments": c.arguments_json} for c in calls],
        ensure_ascii=False,
    )


def _calls_from_json(text: str) -> tuple[ToolCall, ...]:
    if not text:
        return ()
    try:
        items = json.loads(text)
    except ValueError:
        return ()
    return tuple(
        ToolCall(id=str(i.get("id", "")), name=str(i.get("name", "")),
                 arguments_json=str(i.get("arguments", "{}")))
        for i in items if isinstance(i, dict)
    )


class ConversationStore:
    def __init__(self, db: Database) -> None:
        self._db = db

    # --- conversations -----------------------------------------------------

    def create(self, title: str = "", project_id: str | None = None) -> str:
        cid = uuid.uuid4().hex[:12]
        ts = now_iso()
        self._db.execute(
            "INSERT INTO conversations (id, title, created_at, updated_at, project_id) VALUES (?,?,?,?,?)",
            (cid, title, ts, ts, project_id),
        )
        self._db.commit()
        return cid

    def get(self, conversation_id: str) -> ConversationInfo | None:
        row = self._db.execute(
            "SELECT c.*, (SELECT COUNT(*) FROM messages m WHERE m.conversation_id=c.id) AS n "
            "FROM conversations c WHERE c.id=?",
            (conversation_id,),
        ).fetchone()
        return self._info(row) if row else None

    @staticmethod
    def _info(row: Any) -> ConversationInfo:
        return ConversationInfo(
            id=row["id"], title=row["title"], created_at=row["created_at"],
            updated_at=row["updated_at"], message_count=int(row["n"]),
            summary=ConversationSummary.from_json(row["summary"]),
            summary_upto=int(row["summary_upto"]), project_id=row["project_id"],
        )

    def list(self, limit: int = 100, query: str = "") -> list[ConversationInfo]:
        sql = (
            "SELECT c.*, (SELECT COUNT(*) FROM messages m WHERE m.conversation_id=c.id) AS n "
            "FROM conversations c WHERE c.archived=0"
        )
        params: list[Any] = []
        if query:
            sql += (
                " AND (c.title LIKE ? OR EXISTS (SELECT 1 FROM messages m "
                "WHERE m.conversation_id=c.id AND m.content LIKE ?))"
            )
            params += [f"%{query}%", f"%{query}%"]
        sql += " ORDER BY c.updated_at DESC LIMIT ?"
        params.append(limit)
        return [self._info(r) for r in self._db.execute(sql, params).fetchall()]

    def rename(self, conversation_id: str, title: str) -> None:
        self._db.execute("UPDATE conversations SET title=?, updated_at=? WHERE id=?",
                         (title, now_iso(), conversation_id))
        self._db.commit()

    def set_project(self, conversation_id: str, project_id: str | None) -> None:
        self._db.execute("UPDATE conversations SET project_id=? WHERE id=?", (project_id, conversation_id))
        self._db.commit()

    def delete(self, conversation_id: str) -> bool:
        cur = self._db.execute("DELETE FROM conversations WHERE id=?", (conversation_id,))
        self._db.execute("DELETE FROM messages WHERE conversation_id=?", (conversation_id,))
        self._db.commit()
        return cur.rowcount > 0

    # --- messages ----------------------------------------------------------

    def append(self, conversation_id: str, message: Message, *, model: str = "",
               important: bool = False) -> int:
        row = self._db.execute(
            "SELECT COALESCE(MAX(seq), 0) FROM messages WHERE conversation_id=?", (conversation_id,)
        ).fetchone()
        seq = int(row[0]) + 1
        ts = now_iso()
        self._db.execute(
            "INSERT INTO messages (conversation_id, seq, role, content, tool_calls, tool_call_id, "
            "name, model, important, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (conversation_id, seq, message.role, message.content or "",
             _calls_to_json(message.tool_calls), message.tool_call_id, message.name,
             model, 1 if important else 0, ts),
        )
        if message.role == "user":
            self._db.execute(
                "UPDATE conversations SET updated_at=?, title=CASE WHEN title='' THEN ? ELSE title END "
                "WHERE id=?",
                (ts, (message.content or "")[:60], conversation_id),
            )
        else:
            self._db.execute("UPDATE conversations SET updated_at=? WHERE id=?", (ts, conversation_id))
        self._db.commit()
        return seq

    def messages(self, conversation_id: str, *, after_seq: int = 0,
                 limit: int | None = None) -> list[StoredMessage]:
        sql = "SELECT * FROM messages WHERE conversation_id=? AND seq>? ORDER BY seq"
        params: list[Any] = [conversation_id, after_seq]
        rows = self._db.execute(sql, params).fetchall()
        out = [
            StoredMessage(
                seq=int(r["seq"]), role=r["role"], content=r["content"],
                tool_calls=_calls_from_json(r["tool_calls"]), tool_call_id=r["tool_call_id"],
                name=r["name"], model=r["model"], important=bool(r["important"]),
                created_at=r["created_at"],
            )
            for r in rows
        ]
        return out[-limit:] if limit else out

    def mark_important(self, conversation_id: str, seq: int, important: bool = True) -> None:
        self._db.execute("UPDATE messages SET important=? WHERE conversation_id=? AND seq=?",
                         (1 if important else 0, conversation_id, seq))
        self._db.commit()

    def important_messages(self, conversation_id: str, upto_seq: int) -> list[StoredMessage]:
        return [m for m in self.messages(conversation_id) if m.important and m.seq <= upto_seq]

    def search(self, query: str, conversation_id: str | None = None,
               limit: int = 20) -> list[tuple[str, StoredMessage]]:
        """Full-text LIKE search over the original (uncompacted) history."""
        sql = "SELECT * FROM messages WHERE content LIKE ?"
        params: list[Any] = [f"%{query}%"]
        if conversation_id:
            sql += " AND conversation_id=?"
            params.append(conversation_id)
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(limit)
        return [
            (r["conversation_id"], StoredMessage(
                seq=int(r["seq"]), role=r["role"], content=r["content"],
                model=r["model"], created_at=r["created_at"]))
            for r in self._db.execute(sql, params).fetchall()
        ]

    # --- summary -----------------------------------------------------------

    def set_summary(self, conversation_id: str, summary: ConversationSummary, upto_seq: int) -> None:
        self._db.execute(
            "UPDATE conversations SET summary=?, summary_upto=?, updated_at=? WHERE id=?",
            (summary.to_json(), upto_seq, now_iso(), conversation_id),
        )
        self._db.commit()
