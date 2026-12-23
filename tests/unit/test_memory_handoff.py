"""Memory layers, checkpoints, compaction and cross-LLM handoff (mock providers).

The fake providers record every prompt they receive, so the tests check
what the *next* model actually sees after a switch, a restart or a
compaction: summary, recent messages, task state, done/remaining steps,
tool results, modified files, and the journal guard against repeats.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any, Callable


from assistant.agent.context import ContextBuilder, estimate_messages, extractive_summary, safe_cut_index
from assistant.agent.core import AgentConfig, AgentCore
from assistant.agent.session import Session
from assistant.core.events import EventBus
from assistant.llm.base import (
    Capabilities,
    LLMProvider,
    LLMResponse,
    Message,
    ProviderUnavailable,
    RateLimited,
    ToolCall,
)
from assistant.llm.router import DefaultRouter, RouterConfig
from assistant.memory.conversations import ConversationSummary
from assistant.memory.database import SCHEMA_VERSION, Database
from assistant.memory.models import MemoryEntry, MemoryType, Permanence
from assistant.memory.projects import TaskStep
from assistant.tools.base import Tool, ToolPermission, ToolResult
from assistant.tools.registry import ToolRegistry

# --- fakes -------------------------------------------------------------------

Step = Callable[[list[Message]], LLMResponse]


def say(text: str) -> Step:
    return lambda msgs: LLMResponse(Message("assistant", text))


def call(name: str, args: dict[str, Any], cid: str = "c1") -> Step:
    return lambda msgs: LLMResponse(
        Message("assistant", "", tool_calls=(ToolCall(cid, name, json.dumps(args, ensure_ascii=False)),))
    )


def fail(exc: Exception) -> Step:
    def _f(msgs):
        raise exc
    return _f


class FakeLLM(LLMProvider):
    def __init__(self, name: str, steps: list[Step], *, budget: int = 32000, tools: bool = True) -> None:
        self.name = name
        self.model = name
        self.steps = list(steps)
        self.prompts: list[list[Message]] = []
        self.capabilities = Capabilities(supports_tools=tools, context_window=budget, max_input_tokens=budget)

    def generate(self, messages, tools=(), cancel=None):
        self.prompts.append(list(messages))
        if not self.steps:
            raise ProviderUnavailable("script exhausted")
        return self.steps.pop(0)(list(messages))

    @property
    def last_system(self) -> str:
        return self.prompts[-1][0].content


class WriteFile(Tool):
    """Side-effect tool with a verifiable effect (a dict acts as the disk)."""

    name = "write_note"
    description = "write a note file"
    parameters = {"type": "object", "properties": {"path": {"type": "string"}, "text": {"type": "string"}},
                  "required": ["path"]}
    permission = ToolPermission.SAFE
    has_side_effects = True

    def __init__(self) -> None:
        self.disk: dict[str, str] = {}
        self.runs = 0

    def execute(self, **kw):
        self.runs += 1
        self.disk[kw["path"]] = kw.get("text", "")
        return ToolResult.success({"written": kw["path"]}, tool_name=self.name)

    def verify(self, **kw):
        return kw["path"] in self.disk


def make_session(tmp_path, name: str = "j.db") -> Session:
    db = Database(tmp_path / name)
    return Session.open(db, EventBus(db), system_prompt="SYSTEM")


def make_agent(session: Session, providers: list[FakeLLM], tools: list[Tool] = (), **cfg) -> AgentCore:
    router = DefaultRouter(RouterConfig(primary_provider=providers[0].name,
                                        fallback_providers=[p.name for p in providers[1:]]))
    for p in providers:
        router.register_provider(p)
    registry = ToolRegistry()
    for t in tools:
        registry.register(t)
    return AgentCore(router, registry=registry, session=session,
                     config=AgentConfig(system_prompt="SYSTEM", **cfg))


def kinds(session: Session) -> list[str]:
    return [e.kind for e in session.events.history(limit=500)]


# --- 1. database migration ----------------------------------------------------


class TestMigration:
    def test_v1_database_upgrades_in_place(self, tmp_path) -> None:
        path = tmp_path / "old.db"
        conn = sqlite3.connect(path)
        conn.executescript(
            """
            CREATE TABLE memories (entry_id TEXT PRIMARY KEY, content TEXT NOT NULL,
                memory_type TEXT NOT NULL DEFAULT 'note', importance INTEGER NOT NULL DEFAULT 5,
                source TEXT DEFAULT '', tags TEXT DEFAULT '', created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL, access_count INTEGER DEFAULT 0, metadata TEXT DEFAULT '{}');
            CREATE TABLE schema_version (version INTEGER PRIMARY KEY);
            INSERT INTO schema_version VALUES (1);
            INSERT INTO memories (entry_id, content, memory_type, created_at, updated_at)
                VALUES ('old1', 'Пользователь любит чай', 'preference', '2026-01-01T00:00:00+00:00',
                        '2026-01-01T00:00:00+00:00');
            """
        )
        conn.commit()
        conn.close()

        db = Database(path)
        assert db.schema_version == SCHEMA_VERSION
        session = Session.open(db, EventBus(db))
        old = session.memory.get("old1")
        assert old is not None and old.permanence is Permanence.PERMANENT
        # New layers are usable on the upgraded file.
        cid = session.conversations.create("t")
        session.conversations.append(cid, Message("user", "привет"))
        assert len(session.conversations.messages(cid)) == 1
        db.close()
        # Re-opening does not re-apply migrations.
        assert Database(path).schema_version == SCHEMA_VERSION


# --- 2. layers ----------------------------------------------------------------


class TestLayers:
    def test_conversation_store_keeps_full_history(self, tmp_path) -> None:
        s = make_session(tmp_path)
        cid = s.ensure_conversation()
        for i in range(30):
            s.record(Message("user" if i % 2 == 0 else "assistant", f"сообщение {i}"))
        s.conversations.set_summary(cid, ConversationSummary(facts=["x"]), upto_seq=20)
        assert len(s.conversations.messages(cid)) == 30  # originals are never deleted
        assert s.conversations.get(cid).summary_upto == 20
        assert s.conversations.search("сообщение 3", cid)
        assert s.conversations.get(cid).title.startswith("сообщение 0")

    def test_long_term_temporary_expires(self, tmp_path) -> None:
        s = make_session(tmp_path)
        s.memory.store(MemoryEntry("Всегда отвечай кратко", MemoryType.INSTRUCTION))
        s.memory.store(MemoryEntry("Сегодня работаю из дома", MemoryType.FACT, permanence=Permanence.TEMPORARY,
                                   expires_at=datetime.now(timezone.utc) - timedelta(hours=1)))
        contents = [e.content for e in s.memory.search(limit=10)]
        assert "Всегда отвечай кратко" in contents
        assert "Сегодня работаю из дома" not in contents
        assert s.memory.purge_expired() == 1
        assert s.memory.find_duplicate("всегда отвечай КРАТКО") is not None

    def test_instructions_always_in_prompt(self, tmp_path) -> None:
        s = make_session(tmp_path)
        s.memory.store(MemoryEntry("Всегда отвечай кратко", MemoryType.INSTRUCTION))
        s.memory.store(MemoryEntry("Любит Python", MemoryType.INTEREST))
        s.ensure_conversation()
        block, _ = s.memory_block("p", query="погода")
        assert "Всегда отвечай кратко" in block
        block2, _ = s.memory_block("p", query="python проект")
        assert "Любит Python" in block2

    def test_projects_and_notes(self, tmp_path) -> None:
        s = make_session(tmp_path)
        jarvis = s.projects.upsert("Jarvis", path="C:/Project", technologies=["Python", "PySide6"])
        s.projects.upsert("Jarvis GUI")
        s.projects.add_note(jarvis.id, "decision", "GUI на PySide6")
        s.projects.add_note(jarvis.id, "next_action", "сделать страницу памяти")
        assert s.projects.resolve("продолжим проект Jarvis GUI").name == "Jarvis GUI"
        assert s.projects.resolve("в Jarvis добавь кнопку").name == "Jarvis"
        state = s.projects.render_state(jarvis)
        assert "PySide6" in state and "сделать страницу памяти" in state

    def test_contacts_never_guess(self, tmp_path) -> None:
        s = make_session(tmp_path)
        s.contacts.add("Андрей", "telegram", "@andrey_one")
        s.contacts.add("Андрей", "telegram", "@andrey_two", note="коллега")
        s.contacts.add("Андрей", "telegram", "@andrey_one")  # duplicate ignored
        found = s.contacts.resolve("Андрею", "telegram")
        assert {c.username for c in found} == {"@andrey_one", "@andrey_two"}

    def test_journal_records_and_modified_files(self, tmp_path) -> None:
        s = make_session(tmp_path)
        s.ensure_conversation()
        task = s.start_task("t", "r")
        rec = s.journal.start("write_file", {"path": "a.txt"}, side_effect=True, task_id=task.id,
                              conversation_id=s.conversation_id)
        s.journal.finish(rec.id, "succeeded", result='{"ok":1}')
        assert s.journal.previous("write_file", {"path": "a.txt"}, task_id=task.id).status == "succeeded"
        assert s.journal.previous("write_file", {"path": "b.txt"}, task_id=task.id) is None
        assert s.journal.modified_paths(task.id) == ["a.txt"]


# --- 3. checkpoints & compaction --------------------------------------------


class TestCheckpointAndCompaction:
    def test_checkpoint_roundtrip(self, tmp_path) -> None:
        s = make_session(tmp_path)
        s.ensure_conversation()
        s.record(Message("user", "сделай отчёт"))
        task = s.start_task("Отчёт", "сделай отчёт")
        task.steps = [TaskStep("собрать данные", "done"), TaskStep("написать текст")]
        task.next_action = "написать текст"
        s.tasks.save(task)
        cp = s.checkpoint("manual")
        loaded = s.checkpoints.latest(task_id=task.id)
        assert loaded.id == cp.id
        assert loaded.steps_done == ["собрать данные"] and loaded.steps_remaining == ["написать текст"]
        assert loaded.last_user_request == "сделай отчёт"
        text = loaded.render_handoff()
        assert "Уже выполнено" in text and "Осталось сделать" in text and "написать текст" in text

    def test_safe_cut_never_splits_tool_group(self, tmp_path) -> None:
        s = make_session(tmp_path)
        cid = s.ensure_conversation()
        s.record(Message("user", "u1"))
        s.record(Message("assistant", "", tool_calls=(ToolCall("1", "t", "{}"),)))
        s.record(Message("tool", "r", tool_call_id="1", name="t"))
        s.record(Message("assistant", "a1"))
        s.record(Message("user", "u2"))
        msgs = s.conversations.messages(cid)
        for keep in range(1, 5):
            cut = safe_cut_index(msgs, keep)
            assert cut == 0 or msgs[cut].role != "tool"

    def test_compaction_at_threshold_preserves_facts(self, tmp_path) -> None:
        s = make_session(tmp_path)
        cid = s.ensure_conversation()
        seq = s.record(Message("user", "Запомни: дедлайн проекта 15 января, это важно"), important=True)
        assert seq
        for i in range(40):
            s.record(Message("user", f"вопрос {i} " + "текст " * 40))
            s.record(Message("assistant", f"ответ {i} " + "слово " * 40))
        small = FakeLLM("small", [], budget=3000)
        builder = ContextBuilder(s, threshold=0.75, keep_recent=6)
        built = builder.build(small)
        assert built.compacted
        assert built.estimated_tokens <= int(3000 * 0.75) or len(built.messages) <= 4
        info = s.conversations.get(cid)
        assert info.summary_upto > 0
        assert "15 января" in info.summary.render()  # important message copied verbatim
        assert "compaction" in kinds(s) and s.checkpoints.latest(cid) is not None
        # Original messages stay searchable after compaction.
        assert s.conversations.search("вопрос 3", cid)

    def test_llm_summarizer_used_when_available(self, tmp_path) -> None:
        s = make_session(tmp_path)
        s.ensure_conversation()
        for i in range(30):
            s.record(Message("user", f"пункт {i} " + "x " * 200))
        builder = ContextBuilder(s, threshold=0.75, keep_recent=4)
        prompts = []
        builder.summarizer = lambda prompt: (prompts.append(prompt), json.dumps(
            {"topic": "тест", "facts": ["факт из LLM"], "decisions": ["решение A"]}, ensure_ascii=False))[1]
        assert builder.build(FakeLLM("m", [], budget=2500)).compacted
        assert "пункт 0" in prompts[0]  # the transcript of the old part went to the summarizer
        summary = s.conversations.get(s.conversation_id).summary
        assert "факт из LLM" in summary.facts and "решение A" in summary.decisions

    def test_extractive_fallback(self, tmp_path) -> None:
        s = make_session(tmp_path)
        cid = s.ensure_conversation()
        s.record(Message("user", "всегда используй русский язык"))
        s.record(Message("assistant", "Хорошо"))
        summary = extractive_summary(s.conversations.messages(cid))
        assert not summary.is_empty


# --- 4. cross-LLM handoff ----------------------------------------------------


class TestHandoff:
    def test_switch_mid_task_passes_state_and_no_repeat(self, tmp_path) -> None:
        s = make_session(tmp_path)
        tool = WriteFile()
        first = FakeLLM("nvidia:a", [
            call("write_note", {"path": "report.md", "text": "часть 1"}),
            fail(RateLimited("429", status=429)),
        ])
        second = FakeLLM("groq:b", [
            # The second model tries to redo the same write: must be blocked.
            call("write_note", {"path": "report.md", "text": "часть 1"}, cid="c2"),
            say("Готово, файл report.md записан."),
        ])
        agent = make_agent(s, [first, second], [tool])
        result = agent.process_message("Создай report.md с первой частью")
        assert result.success, result.error
        assert result.model_used == "groq:b"
        assert tool.runs == 1  # duplicate side effect blocked
        handoff_prompt = second.prompts[0][0].content
        assert "СОСТОЯНИЕ РАБОТЫ" in handoff_prompt
        assert "nvidia:a" in handoff_prompt  # who stopped and why
        assert "write_note" in handoff_prompt and "НЕ повторяй" in handoff_prompt
        assert "report.md" in handoff_prompt  # modified files
        assert "Создай report.md" in handoff_prompt  # last request
        # The full message history (incl. the tool exchange) went to the next model.
        roles = [m.role for m in second.prompts[0]]
        assert roles[:2] == ["system", "user"] and "tool" in roles
        # No hidden reasoning field is ever forwarded: only plain roles.
        assert set(roles) <= {"system", "user", "assistant", "tool"}
        ev = kinds(s)
        assert "api_error" in ev and "provider_switch" in ev and "duplicate_blocked" in ev
        assert "checkpoint" in ev

    def test_three_providers_chain(self, tmp_path) -> None:
        s = make_session(tmp_path)
        a = FakeLLM("nvidia:a", [fail(ProviderUnavailable("timeout"))])
        b = FakeLLM("groq:b", [fail(RateLimited("429"))])
        c = FakeLLM("openrouter:c:free", [say("ответ третьей модели")])
        result = make_agent(s, [a, b, c]).process_message("Привет")
        assert result.response == "ответ третьей модели"
        assert c.prompts[0][-1].content == "Привет"

    def test_smaller_model_gets_compacted_context(self, tmp_path) -> None:
        s = make_session(tmp_path)
        s.ensure_conversation()
        for i in range(40):
            s.record(Message("user", f"старый вопрос {i} " + "контекст " * 30))
            s.record(Message("assistant", f"старый ответ {i} " + "детали " * 30))
        big = FakeLLM("nvidia:big", [fail(ProviderUnavailable("down"))], budget=64000)
        summary_json = json.dumps({"topic": "старые вопросы", "facts": ["было 40 вопросов"]}, ensure_ascii=False)
        # The small model is asked to summarise first (big one is down), then answers.
        small = FakeLLM("groq:small", [say(summary_json), say("ok")], budget=3000)
        result = make_agent(s, [big, small]).process_message("новый вопрос")
        assert result.response == "ok"
        answer_prompt = small.prompts[-1]
        assert "сжимаешь" in small.prompts[0][0].content
        assert estimate_messages(answer_prompt) < estimate_messages(big.prompts[0])
        assert estimate_messages(answer_prompt) <= 3000
        assert "СВОДКА" in answer_prompt[0].content and "было 40 вопросов" in answer_prompt[0].content
        assert answer_prompt[-1].content == "новый вопрос"

    def test_all_fail_keeps_task_interrupted(self, tmp_path) -> None:
        s = make_session(tmp_path)
        tool = WriteFile()
        a = FakeLLM("a", [call("write_note", {"path": "x"}), fail(ProviderUnavailable("down"))])
        b = FakeLLM("b", [fail(ProviderUnavailable("down")), fail(ProviderUnavailable("down"))])
        result = make_agent(s, [a, b], [tool]).process_message("запиши x")
        assert not result.success
        tasks = s.tasks.list()
        assert tasks and tasks[0].status == "interrupted"
        assert s.checkpoints.latest(task_id=tasks[0].id) is not None


# --- 5. restart / restore ------------------------------------------------------


class TestRestore:
    def test_task_resumes_after_restart_without_repeating(self, tmp_path) -> None:
        s1 = make_session(tmp_path, "r.db")
        tool = WriteFile()
        a = FakeLLM("a", [
            call("write_note", {"path": "step1.txt", "text": "1"}),
            fail(ProviderUnavailable("down")),
        ])
        res = make_agent(s1, [a], [tool]).process_message("Сделай шаги 1 и 2")
        assert not res.success
        task_id = s1.tasks.list()[0].id
        s1.db.close()

        # "Restart": a new Session on the same database file.
        s2 = make_session(tmp_path, "r.db")
        open_tasks = s2.tasks.open_tasks()
        assert [t.id for t in open_tasks] == [task_id]
        b = FakeLLM("b", [
            call("write_note", {"path": "step1.txt", "text": "1"}),  # would be a repeat
            call("write_note", {"path": "step2.txt", "text": "2"}, cid="c3"),
            say("Шаг 2 выполнен"),
        ])
        agent = make_agent(s2, [b], [tool])
        result = agent.resume_task(task_id)
        assert result.success, result.error
        assert tool.runs == 2 and set(tool.disk) == {"step1.txt", "step2.txt"}
        system = b.prompts[0][0].content
        assert "СОСТОЯНИЕ РАБОТЫ" in system and "step1.txt" in system
        assert "task_restored" in kinds(s2)
        assert s2.tasks.get(task_id).status == "completed"

    def test_unknown_outcome_is_verified(self, tmp_path) -> None:
        s = make_session(tmp_path, "u.db")
        s.ensure_conversation()
        task = s.start_task("t", "r")
        tool = WriteFile()
        tool.disk["done.txt"] = "already there"  # effect is present on "disk"
        rec = s.journal.start("write_note", {"path": "done.txt"}, side_effect=True, task_id=task.id,
                              conversation_id=s.conversation_id)
        assert rec.status == "running"
        s.db.close()
        s2 = make_session(tmp_path, "u.db")  # crash -> running becomes unknown
        assert s2.journal.previous("write_note", {"path": "done.txt"}, task_id=task.id).status == "unknown"
        s2.restore_task(task.id)
        agent = make_agent(s2, [FakeLLM("m", [])], [tool])
        out = agent._execute_tool("write_note", json.dumps({"path": "done.txt"}))
        assert out.is_success and out.data["verified"] is True
        assert tool.runs == 0

    def test_unknown_outcome_without_verify_asks_to_check(self, tmp_path) -> None:
        s = make_session(tmp_path)
        s.ensure_conversation()
        task = s.start_task("t", "r")

        class Opaque(WriteFile):
            name = "send_thing"

            def verify(self, **kw):
                return None

        tool = Opaque()
        rec = s.journal.start("send_thing", {"path": "p"}, side_effect=True, task_id=task.id,
                              conversation_id=s.conversation_id)
        s.journal.finish(rec.id, "unknown")
        agent = make_agent(s, [FakeLLM("m", [])], [tool])
        out = agent._execute_tool("send_thing", json.dumps({"path": "p"}))
        assert not out.is_success and "неизвестен" in out.error
        assert tool.runs == 0

    def test_explicit_repeat_needs_confirmation(self, tmp_path) -> None:
        s = make_session(tmp_path)
        s.ensure_conversation()
        task = s.start_task("t", "r")
        tool = WriteFile()
        agent = make_agent(s, [FakeLLM("m", [])], [tool])
        assert agent._execute_tool("write_note", '{"path": "a"}').is_success
        blocked = agent._execute_tool("write_note", '{"path": "a"}')
        assert blocked.data["already_done"] and tool.runs == 1
        # _confirm_repeat forces a confirmation; without a UI callback it is denied.
        forced = agent._execute_tool("write_note", '{"path": "a", "_confirm_repeat": true}')
        assert not forced.is_success and tool.runs == 1
        assert task.id == s.task_id


# --- 6. memory tools -----------------------------------------------------------


class TestMemoryTools:
    def test_remember_dedupe_and_forget(self, tmp_path) -> None:
        from assistant.tools.memory_tools import MemoryForgetTool, MemoryRememberTool

        s = make_session(tmp_path)
        remember = MemoryRememberTool(s)
        r1 = remember.execute(content="Предпочитает тёмную тему", memory_type="preference")
        r2 = remember.execute(content="предпочитает тёмную тему", memory_type="preference")
        assert r1.data["stored"] and not r2.data["stored"]
        temp = remember.execute(content="На этой неделе в отпуске", memory_type="fact",
                                permanence="temporary", ttl_days=3)
        entry = s.memory.get(temp.data["id"])
        assert entry.permanence is Permanence.TEMPORARY and entry.expires_at is not None
        assert MemoryForgetTool(s).execute(id=r1.data["id"]).data["deleted"]

    def test_task_plan_survives_switch(self, tmp_path) -> None:
        s = make_session(tmp_path)
        first = FakeLLM("a", [
            call("task_plan", {"steps": ["скачать", "распаковать", "установить"], "done": [1],
                               "next_action": "распаковать"}),
            fail(ProviderUnavailable("down")),
        ])
        second = FakeLLM("b", [say("Продолжаю: распаковываю")])
        from assistant.tools.memory_tools import register_memory_tools

        agent = make_agent(s, [first, second])
        register_memory_tools(agent.registry, s)
        agent.process_message("Установи программу")
        system = second.prompts[0][0].content
        assert "- скачать" in system.split("Уже выполнено:")[1]
        assert "распаковать" in system.split("Осталось сделать:")[1]
        assert "Следующее действие: распаковать" in system

    def test_registered_tool_names_valid(self, tmp_path) -> None:
        from assistant.tools.memory_tools import register_memory_tools
        from assistant.tools.registry import TOOL_NAME_RE

        reg = ToolRegistry()
        register_memory_tools(reg, make_session(tmp_path))
        names = [spec["name"] for spec in reg.get_specs()]
        assert len(names) == 10 and all(TOOL_NAME_RE.match(n) for n in names)


class TestUnicodeMatching:
    """SQLite lower()/LIKE fold only ASCII; the DB registers Unicode versions."""

    def test_cyrillic_case_insensitive_search(self, tmp_path) -> None:
        s = make_session(tmp_path)
        s.memory.store(MemoryEntry("Любимый Редактор — VS Code", MemoryType.PREFERENCE))
        assert s.memory.search(query="редактор")
        assert s.memory.find_duplicate("ЛЮБИМЫЙ редактор — vs code") is not None
        cid = s.ensure_conversation()
        s.record(Message("user", "Открой Проект Джарвис"))
        assert s.conversations.search("проект джарвис", cid)
        assert s.projects.upsert("Джарвис").id == s.projects.upsert("джарвис").id

    def test_like_wildcards(self, tmp_path) -> None:
        s = make_session(tmp_path)
        s.memory.store(MemoryEntry("a_b 100% (x)", MemoryType.NOTE))
        assert s.memory.search(query="100%")
        assert s.memory.search(query="(x)")


class TestLegacyChatImport:
    def test_import_once_with_original_dates(self, tmp_path) -> None:
        from assistant.app import migrate_legacy_chats

        chats = tmp_path / "chats"
        chats.mkdir()
        (chats / "chat-1.json").write_text(json.dumps({
            "chat_id": "chat-1", "title": "Старый чат", "created_at": "2026-10-08T19:20:18+00:00",
            "messages": [{"role": "user", "text": "привет", "ts": ""},
                         {"role": "assistant", "text": "Здравствуйте", "ts": ""}],
        }, ensure_ascii=False), encoding="utf-8")
        s = make_session(tmp_path)
        assert migrate_legacy_chats(s, chats) == 1
        assert migrate_legacy_chats(s, chats) == 0  # idempotent
        [info] = s.conversations.list()
        assert info.title == "Старый чат" and info.created_at.startswith("2026-10-08")
        assert [m.role for m in s.conversations.messages(info.id)] == ["user", "assistant"]
        assert (chats / "chat-1.json").exists()  # originals untouched
