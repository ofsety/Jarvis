"""Layer 3 - Project and Task Memory.

Projects: name, path, technologies, aliases and typed notes (decision,
milestone_done, milestone_todo, error_solution, next_action, note).
Tasks: one multi-step request with a plan of steps (each ``todo``/``done``/
``failed``), the next action and a final result. A task that was not
finished (provider outage, crash, cancel) stays ``active``/``interrupted``
and can be resumed after a restart.
"""
from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from assistant.i18n import tr
from assistant.memory.conversations import now_iso
from assistant.memory.database import Database

NOTE_KINDS = ("decision", "milestone_done", "milestone_todo", "error_solution", "next_action", "tech", "note")
TASK_OPEN = ("active", "interrupted")
TASK_STATUSES = ("active", "interrupted", "completed", "failed", "cancelled")


@dataclass
class Project:
    id: str
    name: str
    path: str = ""
    description: str = ""
    technologies: list[str] = field(default_factory=list)
    aliases: list[str] = field(default_factory=list)
    status: str = "active"
    created_at: str = ""
    updated_at: str = ""


@dataclass
class ProjectNote:
    id: str
    project_id: str
    kind: str
    content: str
    status: str = "open"
    created_at: str = ""
    updated_at: str = ""


@dataclass
class TaskStep:
    text: str
    status: str = "todo"  # todo | done | failed | skipped
    note: str = ""


@dataclass
class Task:
    id: str
    title: str
    request: str = ""
    status: str = "active"
    steps: list[TaskStep] = field(default_factory=list)
    next_action: str = ""
    result: str = ""
    conversation_id: str | None = None
    project_id: str | None = None
    created_at: str = ""
    updated_at: str = ""

    @property
    def done_steps(self) -> list[TaskStep]:
        return [s for s in self.steps if s.status == "done"]

    @property
    def remaining_steps(self) -> list[TaskStep]:
        return [s for s in self.steps if s.status in ("todo", "failed")]

    @property
    def is_open(self) -> bool:
        return self.status in TASK_OPEN


def _steps_to_json(steps: list[TaskStep]) -> str:
    return json.dumps([s.__dict__ for s in steps], ensure_ascii=False)


def _steps_from_json(text: str) -> list[TaskStep]:
    try:
        items = json.loads(text or "[]")
    except ValueError:
        return []
    return [TaskStep(str(i.get("text", "")), str(i.get("status", "todo")), str(i.get("note", "")))
            for i in items if isinstance(i, dict)]


class ProjectStore:
    def __init__(self, db: Database) -> None:
        self._db = db

    # --- projects ----------------------------------------------------------

    def upsert(self, name: str, *, path: str = "", description: str = "",
               technologies: list[str] | None = None, aliases: list[str] | None = None) -> Project:
        existing = self.get_by_name(name)
        ts = now_iso()
        if existing:
            existing.path = path or existing.path
            existing.description = description or existing.description
            for tech in technologies or []:
                if tech not in existing.technologies:
                    existing.technologies.append(tech)
            for alias in aliases or []:
                if alias not in existing.aliases:
                    existing.aliases.append(alias)
            self._db.execute(
                "UPDATE projects SET path=?, description=?, technologies=?, aliases=?, updated_at=? WHERE id=?",
                (existing.path, existing.description, json.dumps(existing.technologies, ensure_ascii=False),
                 json.dumps(existing.aliases, ensure_ascii=False), ts, existing.id),
            )
            self._db.commit()
            return existing
        pid = uuid.uuid4().hex[:10]
        self._db.execute(
            "INSERT INTO projects (id, name, path, description, technologies, aliases, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (pid, name.strip(), path, description, json.dumps(technologies or [], ensure_ascii=False),
             json.dumps(aliases or [], ensure_ascii=False), ts, ts),
        )
        self._db.commit()
        return self.get(pid)  # type: ignore[return-value]

    @staticmethod
    def _project(row: Any) -> Project:
        return Project(
            id=row["id"], name=row["name"], path=row["path"], description=row["description"],
            technologies=json.loads(row["technologies"] or "[]"), aliases=json.loads(row["aliases"] or "[]"),
            status=row["status"], created_at=row["created_at"], updated_at=row["updated_at"],
        )

    def get(self, project_id: str) -> Project | None:
        row = self._db.execute("SELECT * FROM projects WHERE id=?", (project_id,)).fetchone()
        return self._project(row) if row else None

    def get_by_name(self, name: str) -> Project | None:
        row = self._db.execute("SELECT * FROM projects WHERE ulower(name)=ulower(?)", (name.strip(),)).fetchone()
        return self._project(row) if row else None

    def list(self) -> list[Project]:
        return [self._project(r) for r in self._db.execute("SELECT * FROM projects ORDER BY updated_at DESC").fetchall()]

    def delete(self, project_id: str) -> bool:
        cur = self._db.execute("DELETE FROM projects WHERE id=?", (project_id,))
        self._db.execute("DELETE FROM project_notes WHERE project_id=?", (project_id,))
        self._db.commit()
        return cur.rowcount > 0

    def update(self, project_id: str, **fields: Any) -> None:
        allowed = {"name", "path", "description", "status"}
        sets, params = [], []
        for key, value in fields.items():
            if key in allowed:
                sets.append(f"{key}=?")
                params.append(value)
            elif key in ("technologies", "aliases"):
                sets.append(f"{key}=?")
                params.append(json.dumps(list(value), ensure_ascii=False))
        if not sets:
            return
        params += [now_iso(), project_id]
        self._db.execute(f"UPDATE projects SET {', '.join(sets)}, updated_at=? WHERE id=?", params)
        self._db.commit()

    def resolve(self, text: str, cwd: str | None = None) -> Project | None:
        """Which project does ``text`` refer to? Name/alias/path match.

        Longest match wins, so "Jarvis GUI" beats "Jarvis". Returns None when
        nothing matches; callers then fall back to the conversation's project.
        """
        lowered = (text or "").lower()
        best: tuple[int, Project] | None = None
        for project in self.list():
            names = [project.name, *project.aliases]
            if project.path:
                names.append(project.path)
                names.append(Path(project.path).name)
            for name in names:
                n = name.strip().lower()
                if len(n) < 3:
                    continue
                if re.search(rf"(?<![\w]){re.escape(n)}(?![\w])", lowered) or (
                    cwd and project.path and Path(cwd).resolve().as_posix().lower().startswith(
                        Path(project.path).resolve().as_posix().lower())
                ):
                    if best is None or len(n) > best[0]:
                        best = (len(n), project)
        return best[1] if best else None

    # --- notes -------------------------------------------------------------

    def add_note(self, project_id: str, kind: str, content: str, status: str = "open") -> ProjectNote:
        if kind not in NOTE_KINDS:
            kind = "note"
        nid = uuid.uuid4().hex[:10]
        ts = now_iso()
        self._db.execute(
            "INSERT INTO project_notes (id, project_id, kind, content, status, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?)",
            (nid, project_id, kind, content.strip(), status, ts, ts),
        )
        self._db.execute("UPDATE projects SET updated_at=? WHERE id=?", (ts, project_id))
        self._db.commit()
        return ProjectNote(nid, project_id, kind, content.strip(), status, ts, ts)

    def notes(self, project_id: str, kind: str | None = None) -> list[ProjectNote]:
        sql = "SELECT * FROM project_notes WHERE project_id=?"
        params: list[Any] = [project_id]
        if kind:
            sql += " AND kind=?"
            params.append(kind)
        sql += " ORDER BY created_at"
        return [ProjectNote(r["id"], r["project_id"], r["kind"], r["content"], r["status"],
                            r["created_at"], r["updated_at"])
                for r in self._db.execute(sql, params).fetchall()]

    def update_note(self, note_id: str, *, content: str | None = None, status: str | None = None,
                    kind: str | None = None) -> None:
        row = self._db.execute("SELECT * FROM project_notes WHERE id=?", (note_id,)).fetchone()
        if not row:
            return
        self._db.execute(
            "UPDATE project_notes SET content=?, status=?, kind=?, updated_at=? WHERE id=?",
            (content if content is not None else row["content"], status or row["status"],
             kind if kind in NOTE_KINDS else row["kind"], now_iso(), note_id),
        )
        self._db.commit()

    def delete_note(self, note_id: str) -> bool:
        cur = self._db.execute("DELETE FROM project_notes WHERE id=?", (note_id,))
        self._db.commit()
        return cur.rowcount > 0

    def render_state(self, project: Project, limit: int = 8) -> str:
        """Compact project state for the model prompt."""
        lines = [tr("Проект: {0}", project.name) + (f" ({project.path})" if project.path else "")]
        if project.description:
            lines.append(tr("Описание: {0}", project.description))
        if project.technologies:
            lines.append(tr("Технологии: ") + ", ".join(project.technologies))
        titles = {
            "decision": tr("Решения"), "milestone_done": tr("Завершённые этапы"),
            "milestone_todo": tr("Незавершённые этапы"), "error_solution": tr("Ошибки и решения"),
            "next_action": tr("Следующие действия"), "tech": tr("Техника"), "note": tr("Заметки"),
        }
        for kind in NOTE_KINDS:
            notes = [n for n in self.notes(project.id, kind) if n.status != "archived"]
            if notes:
                lines.append(f"{titles[kind]}:")
                lines.extend(f"- {n.content}" for n in notes[-limit:])
        return "\n".join(lines)


class TaskStore:
    def __init__(self, db: Database) -> None:
        self._db = db

    def create(self, title: str, *, request: str = "", conversation_id: str | None = None,
               project_id: str | None = None) -> Task:
        tid = uuid.uuid4().hex[:12]
        ts = now_iso()
        self._db.execute(
            "INSERT INTO tasks (id, conversation_id, project_id, title, request, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?)",
            (tid, conversation_id, project_id, title[:200], request, ts, ts),
        )
        self._db.commit()
        return self.get(tid)  # type: ignore[return-value]

    @staticmethod
    def _task(row: Any) -> Task:
        return Task(
            id=row["id"], title=row["title"], request=row["request"], status=row["status"],
            steps=_steps_from_json(row["steps"]), next_action=row["next_action"], result=row["result"],
            conversation_id=row["conversation_id"], project_id=row["project_id"],
            created_at=row["created_at"], updated_at=row["updated_at"],
        )

    def get(self, task_id: str) -> Task | None:
        row = self._db.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        return self._task(row) if row else None

    def save(self, task: Task) -> None:
        task.updated_at = now_iso()
        self._db.execute(
            "UPDATE tasks SET title=?, request=?, status=?, steps=?, next_action=?, result=?, "
            "project_id=?, updated_at=? WHERE id=?",
            (task.title, task.request, task.status, _steps_to_json(task.steps), task.next_action,
             task.result, task.project_id, task.updated_at, task.id),
        )
        self._db.commit()

    def set_status(self, task_id: str, status: str, result: str = "") -> None:
        task = self.get(task_id)
        if task is None or status not in TASK_STATUSES:
            return
        task.status = status
        if result:
            task.result = result
        self.save(task)

    def open_tasks(self, conversation_id: str | None = None) -> list[Task]:
        sql = "SELECT * FROM tasks WHERE status IN ('active','interrupted')"
        params: list[Any] = []
        if conversation_id:
            sql += " AND conversation_id=?"
            params.append(conversation_id)
        sql += " ORDER BY updated_at DESC"
        return [self._task(r) for r in self._db.execute(sql, params).fetchall()]

    def list(self, limit: int = 100, project_id: str | None = None) -> list[Task]:
        sql = "SELECT * FROM tasks"
        params: list[Any] = []
        if project_id:
            sql += " WHERE project_id=?"
            params.append(project_id)
        sql += " ORDER BY updated_at DESC LIMIT ?"
        params.append(limit)
        return [self._task(r) for r in self._db.execute(sql, params).fetchall()]

    def delete(self, task_id: str) -> bool:
        cur = self._db.execute("DELETE FROM tasks WHERE id=?", (task_id,))
        self._db.commit()
        return cur.rowcount > 0

    def mark_interrupted_on_startup(self) -> int:
        """A restart means every ``active`` task was interrupted."""
        cur = self._db.execute(
            "UPDATE tasks SET status='interrupted', updated_at=? WHERE status='active'", (now_iso(),)
        )
        self._db.commit()
        return cur.rowcount
