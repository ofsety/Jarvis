"""Tools that let the model maintain memory deliberately.

Nothing is stored automatically from every message: the model calls these
tools when information is worth keeping (policy in the system prompt), and
the user can review/edit/delete everything on the GUI Memory page.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any

from assistant.i18n import tr
from assistant.memory.models import MemoryEntry, MemoryImportance, MemoryType, Permanence
from assistant.memory.projects import NOTE_KINDS, TaskStep
from assistant.tools.base import Tool, ToolPermission, ToolResult

if TYPE_CHECKING:  # pragma: no cover
    from assistant.agent.session import Session

_MEMORY_TYPES = [t.value for t in MemoryType if t is not MemoryType.CONVERSATION]

#: A memory of this size is shown whole whatever was asked.
SMALL_MEMORY = 20


class _SessionTool(Tool):
    permission = ToolPermission.SAFE
    # Memory bookkeeping is local and idempotent enough; never block repeats.
    has_side_effects = False
    timeout = 10.0

    def __init__(self, session: Session) -> None:
        self.session = session


class MemoryRememberTool(_SessionTool):
    name = "memory_remember"
    description = (
        "Сохранить в долговременную память устойчивую информацию о пользователе: предпочтение, "
        "постоянную инструкцию, интерес, стиль общения или важный факт. Не сохраняй обычные реплики. "
        "Для временной информации укажи permanence='temporary' и ttl_days. Если в ответе есть similar — "
        "повтори с replace_id (уточнить старую запись) или force=true (это другой факт), либо ничего не делай."
    )
    parameters = {
        "type": "object",
        "properties": {
            "content": {"type": "string", "description": "Короткая самодостаточная формулировка факта"},
            "memory_type": {"type": "string", "enum": _MEMORY_TYPES},
            "permanence": {"type": "string", "enum": ["permanent", "temporary"]},
            "ttl_days": {"type": "integer", "description": "Срок жизни временной записи в днях"},
            "importance": {"type": "string", "enum": ["low", "medium", "high"]},
            "replace_id": {"type": "string"},
            "force": {"type": "boolean"},
        },
        "required": ["content", "memory_type"],
    }

    def execute(self, **kwargs: Any) -> ToolResult:
        content = str(kwargs.get("content", "")).strip()
        if len(content) < 3:
            return ToolResult.failure("content is empty", tool_name=self.name)
        replace = str(kwargs.get("replace_id") or "").strip()
        if replace:
            if not self.session.memory.update(replace, content=content):
                return ToolResult.failure("memory id not found", tool_name=self.name)
            return ToolResult.success({"stored": True, "updated": True, "id": replace}, tool_name=self.name)
        dup, similar = self.session.memory.find_related(content)
        if dup is not None:
            return ToolResult.success({"stored": False, "reason": "already remembered", "id": dup.entry_id,
                                       "content": dup.content}, tool_name=self.name)
        if similar and not kwargs.get("force"):
            return ToolResult.success(
                {"stored": False, "reason": tr("похожее уже записано; дубликаты не создаются"),
                 "similar": [{"id": e.entry_id, "content": e.content} for e in similar],
                 "next": tr("то же самое — ничего не делай; уточнение или замена — replace_id; другой факт — force=true")},
                tool_name=self.name)
        try:
            mtype = MemoryType(str(kwargs.get("memory_type", "fact")))
        except ValueError:
            mtype = MemoryType.FACT
        permanence = Permanence(str(kwargs.get("permanence") or "permanent"))
        expires = None
        if permanence is Permanence.TEMPORARY:
            days = int(kwargs.get("ttl_days") or 7)
            expires = datetime.now(timezone.utc) + timedelta(days=max(1, days))
        importance = {"low": MemoryImportance.LOW, "high": MemoryImportance.HIGH}.get(
            str(kwargs.get("importance", "medium")), MemoryImportance.MEDIUM)
        entry = MemoryEntry(content=content, memory_type=mtype, importance=importance,
                            source="assistant", permanence=permanence, expires_at=expires)
        entry_id = self.session.memory.store(entry)
        return ToolResult.success({"stored": True, "id": entry_id, "type": mtype.value,
                                   "permanence": permanence.value}, tool_name=self.name)


class MemorySearchTool(_SessionTool):
    name = "memory_search"
    description = ("Найти в долговременной памяти и контактах по смыслу («где живёт пользователь», «ник мамы»). "
                   "Самое подходящее — первым; перескажи всё, что относится к вопросу.")
    parameters = {
        "type": "object",
        "properties": {"query": {"type": "string"}, "limit": {"type": "integer"}},
        "required": ["query"],
    }

    def execute(self, **kwargs: Any) -> ToolResult:
        limit = int(kwargs.get("limit") or 10)
        # Nothing matched: show what is remembered rather than claim there is nothing.
        query, memory = str(kwargs.get("query", "")), self.session.memory
        entries = memory.find(query, limit)
        if not entries or memory.count() <= SMALL_MEMORY:  # the best match first, but nothing left out in silence
            seen = {e.entry_id for e in entries}
            entries += [e for e in memory.search(limit=max(limit, SMALL_MEMORY)) if e.entry_id not in seen]
        found: list[dict[str, Any]] = [{"id": e.entry_id, "type": e.memory_type.value, "content": e.content,
                                        "permanence": e.permanence.value} for e in entries]
        people = self.session.people_in(query)
        return ToolResult.success(
            [{"contact_id": c.id, "type": "contact", "name": c.name, "app": c.app, "username": c.username}
             for c in people] + found, tool_name=self.name)


class MemoryForgetTool(_SessionTool):
    name = "memory_forget"
    description = "Удалить запись долговременной памяти по id (когда пользователь просит забыть)."
    parameters = {"type": "object", "properties": {"id": {"type": "string"}}, "required": ["id"]}

    def execute(self, **kwargs: Any) -> ToolResult:
        ok = self.session.memory.delete(str(kwargs.get("id", "")))
        return ToolResult.success({"deleted": ok}, tool_name=self.name) if ok else \
            ToolResult.failure("memory id not found", tool_name=self.name)


class ProjectUpdateTool(_SessionTool):
    name = "project_update"
    group = "projects"
    description = (
        "Запомнить проект пользователя или дополнить его: путь, описание, технологии, а также заметку "
        "(decision, milestone_done, milestone_todo, error_solution, next_action, tech, note)."
    )
    parameters = {
        "type": "object",
        "properties": {
            "name": {"type": "string"},
            "path": {"type": "string"},
            "description": {"type": "string"},
            "technologies": {"type": "array", "items": {"type": "string"}},
            "note_kind": {"type": "string", "enum": list(NOTE_KINDS)},
            "note": {"type": "string"},
        },
        "required": ["name"],
    }

    def execute(self, **kwargs: Any) -> ToolResult:
        project = self.session.projects.upsert(
            str(kwargs["name"]), path=str(kwargs.get("path") or ""),
            description=str(kwargs.get("description") or ""),
            technologies=[str(t) for t in kwargs.get("technologies") or []],
        )
        note_id = None
        if kwargs.get("note"):
            note_id = self.session.projects.add_note(project.id, str(kwargs.get("note_kind") or "note"),
                                                     str(kwargs["note"])).id
        if self.session.conversation_id:
            self.session.conversations.set_project(self.session.conversation_id, project.id)
        return ToolResult.success({"project_id": project.id, "name": project.name, "note_id": note_id},
                                  tool_name=self.name)


class ProjectInfoTool(_SessionTool):
    name = "project_info"
    group = "projects"
    description = "Показать сохранённое состояние проекта (решения, этапы, ошибки, следующие шаги) или список проектов."
    parameters = {"type": "object", "properties": {"name": {"type": "string"}}, "required": []}

    def execute(self, **kwargs: Any) -> ToolResult:
        name = str(kwargs.get("name") or "")
        if not name:
            return ToolResult.success([{"name": p.name, "path": p.path} for p in self.session.projects.list()],
                                      tool_name=self.name)
        project = self.session.projects.get_by_name(name) or self.session.projects.resolve(name)
        if project is None:
            return ToolResult.failure(f"project '{name}' not found", tool_name=self.name)
        return ToolResult.success({"state": self.session.projects.render_state(project)}, tool_name=self.name)


class TaskPlanTool(_SessionTool):
    name = "task_plan"
    group = "projects"
    description = (
        "Для многошаговой задачи: задать план шагов и/или отметить выполненные шаги и следующее действие. "
        "Состояние сохраняется и передаётся другой модели при переключении."
    )
    parameters = {
        "type": "object",
        "properties": {
            "steps": {"type": "array", "items": {"type": "string"}, "description": "Полный план (заменяет прежний)"},
            "done": {"type": "array", "items": {"type": "integer"}, "description": "Номера выполненных шагов (с 1)"},
            "failed": {"type": "array", "items": {"type": "integer"}},
            "next_action": {"type": "string"},
        },
        "required": [],
    }

    def execute(self, **kwargs: Any) -> ToolResult:
        s = self.session
        task = s.current_task()
        if task is None:
            history = s.conversations.messages(s.conversation_id) if s.conversation_id else []
            users = [m for m in history if m.role == "user"]
            request = users[-1].content if users else ""
            task = s.start_task((request or "Задача")[:80], request)
        if kwargs.get("steps"):
            old = {st.text: st for st in task.steps}
            task.steps = [old.get(str(t), TaskStep(str(t))) for t in kwargs["steps"]]
        for key, status in (("done", "done"), ("failed", "failed")):
            for idx in kwargs.get(key) or []:
                i = int(idx) - 1
                if 0 <= i < len(task.steps):
                    task.steps[i].status = status
        if kwargs.get("next_action") is not None:
            task.next_action = str(kwargs["next_action"])
        s.tasks.save(task)
        return ToolResult.success(
            {"task_id": task.id, "steps": [f"{i + 1}. [{st.status}] {st.text}" for i, st in enumerate(task.steps)],
             "next_action": task.next_action},
            tool_name=self.name,
        )


class ContactSaveTool(_SessionTool):
    name = "contact_save"
    group = "messaging"
    description = ("Запомнить, как пользователь называет человека в мессенджере: «это Андрей», «его зовут "
                   "Андрей», «напиши Андрею, ник andy_k». name — имя в именительном падеже (как зовут в "
                   "жизни); username — @ник, телефон или id:<число> (из save_hint результата отправки). "
                   "У одного ника может быть несколько имён («Андрей», «Андрюха») — сохраняй каждое.")
    parameters = {
        "type": "object",
        "properties": {
            "name": {"type": "string"}, "app": {"type": "string"},
            "username": {"type": "string"}, "note": {"type": "string"},
        },
        "required": ["name", "app", "username"],
    }

    def execute(self, **kwargs: Any) -> ToolResult:
        from assistant.voice.speech_text import nominative_name

        name = nominative_name(str(kwargs["name"]))
        app = str(kwargs["app"]).strip().lower()
        username = str(kwargs["username"]).strip()
        if app in ("tg", "телеграм", "телеграмм"):
            app = "telegram"
        if not name or not username:
            return ToolResult.failure(tr("нужны имя и ник"), tool_name=self.name)
        c = self.session.contacts.add(name, app, username, str(kwargs.get("note") or ""))
        names = [x.name for x in self.session.contacts.find_handle(app, username)]
        return ToolResult.success({"id": c.id, "name": c.name, "app": c.app, "username": c.username,
                                   "all_names_for_this_handle": names}, tool_name=self.name)


class ContactForgetTool(_SessionTool):
    name = "contact_forget"
    group = "messaging"
    description = ("Забыть сохранённое имя контакта («это не Андрей», «забудь Андрея»): id из contact_find. "
                   "Если пользователь поправляет имя — забудь старое и сохрани новое через contact_save.")
    parameters = {"type": "object", "properties": {"id": {"type": "string"}}, "required": ["id"]}

    def execute(self, **kwargs: Any) -> ToolResult:
        if self.session.contacts.delete(str(kwargs["id"])):
            return ToolResult.success({"forgotten": kwargs["id"]}, tool_name=self.name)
        return ToolResult.failure(tr("контакт с таким id не найден"), tool_name=self.name)


class ContactFindTool(_SessionTool):
    name = "contact_find"
    group = "messaging"
    description = ("Найти сохранённый контакт по имени. Если найдено несколько — спроси пользователя, "
                   "кого он имеет в виду; никогда не угадывай получателя.")
    parameters = {"type": "object", "properties": {"name": {"type": "string"}, "app": {"type": "string"}},
                  "required": ["name"]}

    def execute(self, **kwargs: Any) -> ToolResult:
        found = self.session.contacts.resolve(str(kwargs["name"]), kwargs.get("app"))
        return ToolResult.success(
            {"matches": [{"id": c.id, "name": c.name, "app": c.app, "username": c.username, "note": c.note}
                         for c in found],
             "ambiguous": len(found) > 1},
            tool_name=self.name,
        )


class ConversationSearchTool(_SessionTool):
    name = "conversation_search"
    description = "Искать в полной исходной истории разговоров (включая сжатые части), если в сводке не хватает деталей."
    parameters = {"type": "object", "properties": {"query": {"type": "string"},
                                                   "current_only": {"type": "boolean"}}, "required": ["query"]}

    def execute(self, **kwargs: Any) -> ToolResult:
        conv = self.session.conversation_id if kwargs.get("current_only") else None
        hits = self.session.conversations.search(str(kwargs["query"]), conv, limit=10)
        return ToolResult.success(
            [{"conversation": cid, "role": m.role, "at": m.created_at, "text": m.content[:500]} for cid, m in hits],
            tool_name=self.name,
        )


def register_memory_tools(registry: Any, session: Session) -> None:
    for cls in (MemoryRememberTool, MemorySearchTool, MemoryForgetTool, ProjectUpdateTool, ProjectInfoTool,
                TaskPlanTool, ContactSaveTool, ContactFindTool, ContactForgetTool, ConversationSearchTool):
        registry.register(cls(session))
