"""Layer 4 - Execution Journal.

Every tool call is recorded before it runs (``running``) and updated when it
finishes (``succeeded`` / ``failed`` / ``denied`` / ``cancelled``). If the
process dies in between, the entry stays ``running`` and is turned into
``unknown`` on the next start.

The journal is what prevents a new model (after a provider switch or a
restart) from blindly repeating side effects such as sending a message or
writing a file:

* same task + same tool + same arguments already ``succeeded`` -> do not
  run again, return the recorded result;
* status ``unknown`` -> the tool's ``verify()`` is asked for the real
  state; if it cannot tell, the call is refused with an explanation.
"""
from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass
from typing import Any

from assistant.memory.conversations import now_iso
from assistant.memory.database import Database

FINAL_STATUSES = ("succeeded", "failed", "denied", "cancelled", "skipped_duplicate")
OPEN_STATUSES = ("pending", "running", "unknown")


def args_hash(tool_name: str, arguments: dict[str, Any]) -> str:
    """Stable hash of a call: tool name + canonical JSON of arguments."""
    canonical = json.dumps(arguments or {}, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(f"{tool_name}|{canonical}".encode()).hexdigest()[:20]


@dataclass
class ActionRecord:
    id: str
    tool_name: str
    arguments: dict[str, Any]
    args_hash: str
    status: str
    side_effect: bool = True
    result: str = ""
    error: str = ""
    provider: str = ""
    task_id: str | None = None
    conversation_id: str | None = None
    created_at: str = ""
    finished_at: str | None = None

    def short(self) -> str:
        args = json.dumps(self.arguments, ensure_ascii=False)[:160]
        outcome = self.error or self.result
        return f"{self.tool_name}({args}) -> {self.status}" + (f": {outcome[:160]}" if outcome else "")


class ExecutionJournal:
    def __init__(self, db: Database) -> None:
        self._db = db

    @staticmethod
    def _record(row: Any) -> ActionRecord:
        try:
            arguments = json.loads(row["arguments"] or "{}")
        except ValueError:
            arguments = {}
        return ActionRecord(
            id=row["id"], tool_name=row["tool_name"], arguments=arguments, args_hash=row["args_hash"],
            status=row["status"], side_effect=bool(row["side_effect"]), result=row["result"],
            error=row["error"], provider=row["provider"], task_id=row["task_id"],
            conversation_id=row["conversation_id"], created_at=row["created_at"],
            finished_at=row["finished_at"],
        )

    def start(self, tool_name: str, arguments: dict[str, Any], *, side_effect: bool,
              task_id: str | None, conversation_id: str | None, provider: str = "") -> ActionRecord:
        aid = uuid.uuid4().hex[:12]
        h = args_hash(tool_name, arguments)
        ts = now_iso()
        self._db.execute(
            "INSERT INTO actions (id, task_id, conversation_id, tool_name, arguments, args_hash, "
            "side_effect, status, provider, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (aid, task_id, conversation_id, tool_name,
             json.dumps(arguments, ensure_ascii=False, default=str), h,
             1 if side_effect else 0, "running", provider, ts),
        )
        self._db.commit()
        return ActionRecord(aid, tool_name, arguments, h, "running", side_effect, provider=provider,
                            task_id=task_id, conversation_id=conversation_id, created_at=ts)

    def finish(self, action_id: str, status: str, *, result: str = "", error: str = "") -> None:
        self._db.execute(
            "UPDATE actions SET status=?, result=?, error=?, finished_at=? WHERE id=?",
            (status, result[:4000], error[:1000], now_iso(), action_id),
        )
        self._db.commit()

    def previous(self, tool_name: str, arguments: dict[str, Any], *,
                 task_id: str | None) -> ActionRecord | None:
        """Latest earlier record of the same call in the same task."""
        if not task_id:
            return None
        row = self._db.execute(
            "SELECT * FROM actions WHERE task_id=? AND args_hash=? ORDER BY created_at DESC, rowid DESC LIMIT 1",
            (task_id, args_hash(tool_name, arguments)),
        ).fetchone()
        return self._record(row) if row else None

    def for_task(self, task_id: str) -> list[ActionRecord]:
        rows = self._db.execute(
            "SELECT * FROM actions WHERE task_id=? ORDER BY created_at, rowid", (task_id,)
        ).fetchall()
        return [self._record(r) for r in rows]

    def recent(self, limit: int = 100, conversation_id: str | None = None) -> list[ActionRecord]:
        sql = "SELECT * FROM actions"
        params: list[Any] = []
        if conversation_id:
            sql += " WHERE conversation_id=?"
            params.append(conversation_id)
        sql += " ORDER BY created_at DESC, rowid DESC LIMIT ?"
        params.append(limit)
        return [self._record(r) for r in self._db.execute(sql, params).fetchall()]

    def mark_unknown_on_startup(self) -> int:
        """Calls still ``running`` at start were cut off: outcome unknown."""
        cur = self._db.execute(
            "UPDATE actions SET status='unknown', error='process stopped before the result was recorded' "
            "WHERE status IN ('running','pending')"
        )
        self._db.commit()
        return cur.rowcount

    def modified_paths(self, task_id: str) -> list[str]:
        """Files touched by succeeded side-effect calls (for checkpoints)."""
        paths: list[str] = []
        for rec in self.for_task(task_id):
            if rec.status != "succeeded" or not rec.side_effect:
                continue
            for key in ("path", "file_path", "destination", "dest", "target", "source"):
                value = rec.arguments.get(key)
                if isinstance(value, str) and value and value not in paths:
                    paths.append(value)
        return paths
