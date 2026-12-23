"""«Стоп» at once, fast answers, memory that finds what it knows."""
from __future__ import annotations

import http.server
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from assistant.agent.core import AgentConfig, AgentCore
from assistant.agent.guides import guides_for, now_line
from assistant.agent.session import Session
from assistant.config.secrets import ApiKey
from assistant.llm.base import (
    AuthError, CancellationToken, Capabilities, LLMProvider, LLMResponse, Message, OperationCancelled,
    ProviderUnavailable, RateLimited, ToolCall, Usage, run_cancellable,
)
from assistant.llm.http import request
from assistant.llm.keypool import KeyPool
from assistant.llm.router import DefaultRouter, RouterConfig
from assistant.memory.database import Database
from assistant.memory.match import city_in
from assistant.memory.models import MemoryEntry, MemoryImportance, MemoryType
from assistant.tools.base import Tool, ToolPermission, ToolResult, ToolStatus
from assistant.tools.memory_tools import MemoryRememberTool, MemorySearchTool
from assistant.tools.more_tools import MoreToolsTool
from assistant.tools.registry import ToolRegistry
from assistant.tools.weather import WeatherTool, register_weather_tools

HOME = "Пользователь живёт в Валенсии (Испания)"


class Model(LLMProvider):
    """Answers after ``delay`` (a hanging model ignores cancellation, like a dead server)."""

    def __init__(self, name: str, answer="ok", delay: float = 0.0, budget: int = 32000) -> None:
        self.name, self.model, self.answer, self.delay = name, name, answer, delay
        self.capabilities = Capabilities(supports_tools=True, context_window=budget, max_input_tokens=budget)
        self.prompts: list[list[Message]] = []
        self.offered: list[set[str]] = []
        self.cancelled = threading.Event()

    def generate(self, messages, tools=(), cancel=None):
        self.prompts.append(list(messages))
        self.offered.append({t.name for t in tools})
        if cancel is not None:
            cancel.on_cancel(self.cancelled.set)
        time.sleep(self.delay)
        answer = self.answer.pop(0) if isinstance(self.answer, list) else self.answer
        if isinstance(answer, Exception):
            raise answer
        msg = answer if isinstance(answer, Message) else Message("assistant", answer)
        return LLMResponse(message=msg, model=self.name, finish_reason="stop", usage=Usage(1, 1))

    def stream(self, messages, cancel=None):
        yield ""

    def is_available(self) -> bool:
        return True


def call(name: str, args: str = "{}", cid: str = "c1") -> ToolCall:
    return ToolCall(id=cid, name=name, arguments_json=args)


@pytest.fixture
def session(tmp_path):
    db = Database(tmp_path / "s.db")
    yield Session.open(db, system_prompt="Ты Jarvis.")
    db.close()


def agent_for(models, session=None, registry=None, **config) -> AgentCore:
    router = DefaultRouter(RouterConfig(models[0].name, [m.name for m in models[1:]], False))
    for m in models:
        router.register_provider(m)
    return AgentCore(router, registry=registry or ToolRegistry(), session=session, config=AgentConfig(**config))


def stop_after(agent, seconds: float) -> list[float]:
    pressed: list[float] = []

    def press() -> None:
        pressed.append(time.monotonic())
        agent.cancel()

    threading.Timer(seconds, press).start()
    return pressed


class TestStop:
    def test_stop_does_not_wait_for_the_model(self, session) -> None:
        agent = agent_for([Model("slow", delay=3)], session)
        pressed = stop_after(agent, 0.1)
        result = agent.process_message("расскажи историю Рима")
        assert result.error == "cancelled" and time.monotonic() - pressed[0] < 0.5
        assert [m.content for m in session.message_history()][-1] == "Остановлено."

    def test_next_request_works(self, session) -> None:
        model = Model("m", delay=1)
        agent = agent_for([model], session)
        stop_after(agent, 0.05)
        agent.process_message("раз")
        model.delay = 0
        assert agent.process_message("два").response == "ok"

    def test_stop_during_a_tool_and_every_call_gets_a_result(self, session) -> None:
        class Slow(Tool):
            name, description, permission = "slow", "", ToolPermission.SAFE
            parameters = {"type": "object", "properties": {}}
            runs = 0

            def execute(self, **_kw):
                Slow.runs += 1
                time.sleep(3)
                return ToolResult.success("done")

        reg = ToolRegistry()
        reg.register(Slow())
        model = Model("m", [Message("assistant", "", (call("slow"), call("slow", cid="c2"))), "готово"])
        agent = agent_for([model], session, reg)
        pressed = stop_after(agent, 0.15)
        assert agent.process_message("сделай").error == "cancelled"
        assert time.monotonic() - pressed[0] < 0.5 and Slow.runs == 1
        results = [m for m in session.message_history() if m.role == "tool"]
        assert [m.tool_call_id for m in results] == ["c1", "c2"]

    def test_child_program_is_ended(self) -> None:
        from assistant.tools import _proc

        class Run(Tool):
            name, description = "run", ""
            parameters = {"type": "object", "properties": {}}
            result = None

            def execute(self, **_kw):
                Run.result = _proc.run([sys.executable, "-c", "import time; time.sleep(20)"], timeout=30)
                return ToolResult.success("x")

        event = threading.Event()
        threading.Timer(0.3, event.set).start()
        start = time.monotonic()
        assert Run().execute_with_timeout(cancel_event=event).status is ToolStatus.CANCELLED
        assert time.monotonic() - start < 1
        while Run.result is None and time.monotonic() - start < 6:
            time.sleep(0.05)
        assert Run.result is not None and "остановлено" in Run.result.stderr

    def test_program_input_and_output_survive_polling(self) -> None:
        from assistant.tools import _proc
        from assistant.tools import base

        base._running.cancel_event = threading.Event()
        try:
            res = _proc.run([sys.executable, "-c", "import sys,time; t=sys.stdin.read(); time.sleep(.5); print(t*2)"],
                            stdin="ab", timeout=20)
        finally:
            base._running.cancel_event = None
        assert res.ok and res.stdout.strip() == "abab"

    def test_connection_is_closed(self) -> None:
        closed = threading.Event()

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                if self.connection.recv(1) == b"":
                    closed.set()

            def log_message(self, *args) -> None: ...

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        token = CancellationToken()
        threading.Timer(0.2, token.cancel).start()
        try:
            with pytest.raises(OperationCancelled):
                request(f"http://127.0.0.1:{server.server_port}/", timeout=10, cancel=token)
            assert closed.wait(2)
        finally:
            server.shutdown()
            server.server_close()

    def test_tokens(self) -> None:
        parent = CancellationToken()
        child, other = CancellationToken(parent), CancellationToken(parent)
        child.cancel()
        assert child.cancelled and not parent.cancelled
        parent.cancel()
        assert other.cancelled
        with pytest.raises(OperationCancelled):
            run_cancellable(lambda: 1, parent)
        assert run_cancellable(lambda: 1, CancellationToken()) == 1


class TestVoiceStop:
    def loop(self, monkeypatch, stt_delay: float = 0.0, words: str = "какая погода", agent=None):
        from assistant.voice import hands_free

        monkeypatch.setattr(hands_free, "play_cue", lambda *_a: None)
        spoken: list[str] = []

        class Stt:
            def transcribe(self, *_a, **_k):
                time.sleep(stt_delay)
                return SimpleNamespace(text=words, error="")

        channel = SimpleNamespace(stt=Stt(), is_speaking=False, stop_speaking=lambda: None,
                                  speak=lambda t, block=True: spoken.append(t))
        listener = SimpleNamespace(on_event=None, listen_now=lambda *_a: None)
        loop = hands_free.HandsFreeLoop(agent, channel, listener, cues=False)
        loop._running = True
        loop._ready.set()
        return loop, spoken

    def test_stop_while_recognizing(self, monkeypatch) -> None:
        asked: list[str] = []
        agent = SimpleNamespace(cancel=lambda: None, process_message=lambda t: asked.append(t))
        loop, spoken = self.loop(monkeypatch, 0.3, agent=agent)
        threading.Timer(0.1, loop.stop_turn).start()
        loop._handle(b"\0\0", "hotkey")
        assert asked == [] and spoken == [] and loop.state == "armed"

    def test_stop_word_while_thinking(self, monkeypatch) -> None:
        stopped = threading.Event()

        def think(_text):
            stopped.wait(3)
            return SimpleNamespace(response="Остановлено.")

        loop, spoken = self.loop(monkeypatch, words="стоп", agent=SimpleNamespace(
            cancel=stopped.set, process_message=think))
        loop._busy.set()
        worker = threading.Thread(target=loop._handle, args=(b"\0\0", "hotkey", "какая погода"))
        worker.start()
        time.sleep(0.05)
        loop._on_event(("utterance", b"\0\0", "wake"))
        worker.join(2)
        assert stopped.is_set() and not worker.is_alive() and spoken == []


class TestSpeed:
    def test_everyday_question_goes_to_the_fast_model(self, session) -> None:
        big, fast = Model("big"), Model("fast")
        agent = agent_for([big, fast], session, fast_chain=("fast",))
        assert agent.process_message("какая погода?").model_used == "fast"
        assert agent.process_message("исправь баг в коде проекта").model_used == "big"
        assert agent.process_message("перескажи: " + "текст " * 200).model_used == "big"

    def test_model_picked_by_hand_stays_first(self, session) -> None:
        agent = agent_for([Model("big"), Model("fast")], session, fast_chain=("fast",))
        agent.auto_route = False
        assert agent.process_message("какая погода?").model_used == "big"

    def test_silent_model_is_overtaken_and_goes_last(self, session) -> None:
        slow, quick = Model("slow", delay=2), Model("quick")
        agent = agent_for([slow, quick], session, hedge_after_s=0.1)
        start = time.monotonic()
        assert agent.process_message("привет").model_used == "quick"
        assert time.monotonic() - start < 1 and slow.cancelled.is_set()
        agent.process_message("ещё вопрос")
        assert len(slow.prompts) == 1  # not asked again for a while

    def test_failure_still_moves_on_at_once(self, session) -> None:
        agent = agent_for([Model("bad", ProviderUnavailable("down")), Model("good")], session, hedge_after_s=30)
        assert agent.process_message("привет").model_used == "good"

    def test_local_model_is_not_a_spare(self, session) -> None:
        local = Model("ollama:x")
        agent = agent_for([Model("cloud", delay=0.4), local], session, hedge_after_s=0.05)
        assert agent.process_message("привет").model_used == "cloud" and local.prompts == []

    def test_old_messages_are_left_out_instead_of_a_summary(self, session) -> None:
        session.ensure_conversation()
        for i in range(8):
            session.record(Message("user", f"вопрос {i} " + "а" * 500))
            session.record(Message("assistant", "ответ " + "б" * 500))
        model = Model("small", budget=2600)
        agent_for([model], session).process_message("какая погода?")
        assert len(model.prompts) == 1  # no summarising call before the answer
        prompt = model.prompts[0]
        assert "Опущено ранних сообщений" in prompt[0].content and prompt[1].role == "user"
        assert prompt[-1].content == "какая погода?"

    def test_prompt_is_short_for_small_talk(self) -> None:
        from assistant.app import register_tools, system_prompt

        reg = ToolRegistry()
        register_tools(reg, None)
        names = [s["name"] for s in reg.get_specs(context="привет")]
        assert "weather" in names and "write_file" not in names and guides_for(names) == ""
        assert len(system_prompt()) < 4000

    def test_now(self) -> None:
        from datetime import datetime

        assert now_line(datetime(2026, 12, 23, 14, 5)).startswith("СЕЙЧАС: среда, 23 декабря 2026, 14:05")

    def test_model_turns_a_group_on(self, session) -> None:
        from assistant.app import register_tools

        reg = ToolRegistry()
        register_tools(reg, session)
        model = Model("m", [Message("assistant", "", (call("more_tools", '{"groups": ["media"]}'),)), "ok", "ok"])
        agent = agent_for([model], session, reg)
        agent.process_message("сделай красиво")
        assert "spotify" not in model.offered[0] and "spotify" in model.offered[1]
        assert "МУЗЫКА" in model.prompts[1][0].content
        assert MoreToolsTool(reg).execute(groups=["нет"]).status is ToolStatus.ERROR


class TestPools:
    def pool(self) -> KeyPool:
        return KeyPool("X", [ApiKey("X", 1, "k" * 20)])

    def fail(self, pool: KeyPool, exc: Exception) -> None:
        pool.report_failure(next(iter(pool.candidates())), exc)

    def test_hanging_model_does_not_disable_the_others(self) -> None:
        pool = self.pool()
        a, b = pool.scoped("a"), pool.scoped("b")
        self.fail(a, ProviderUnavailable("timeout"))
        assert not a.has_usable_key() and b.has_usable_key() and pool.has_usable_key()

    def test_account_limit_is_respected_by_every_model(self) -> None:
        pool = self.pool()
        a, b = pool.scoped("a"), pool.scoped("b")
        self.fail(a, RateLimited("429", status=429, retry_after=60))
        assert not b.has_usable_key() and not pool.has_usable_key()

    def test_limits_per_model_and_bad_key(self) -> None:
        pool = self.pool()
        a, b = pool.scoped("a", own_limits=True), pool.scoped("b", own_limits=True)
        self.fail(a, RateLimited("429", status=429, retry_after=60))
        assert b.has_usable_key()
        self.fail(b, AuthError("401", status=401))
        assert not pool.has_usable_key() and not a.has_usable_key()


class TestMemory:
    def remember(self, session, text: str, **kw) -> dict:
        return MemoryRememberTool(session).execute(content=text, memory_type="fact", **kw).data

    def test_facts_are_always_in_the_prompt(self, session) -> None:
        session.memory.store(MemoryEntry(HOME, MemoryType.FACT, MemoryImportance.HIGH))
        assert HOME in session.memory_block("m", query="Привет! Какая сейчас погода?")[0]

    @pytest.mark.parametrize("query", ["город", "локация", "где я живу", "адрес", "Валенсия", "валенсию"])
    def test_found_by_meaning(self, session, query) -> None:
        session.memory.store(MemoryEntry("Пользователь любит чай"))
        session.memory.store(MemoryEntry(HOME))
        assert [e.content for e in session.memory.find(query)] == [HOME]

    def test_search_shows_everything_rather_than_nothing(self, session) -> None:
        session.memory.store(MemoryEntry(HOME))
        assert MemorySearchTool(session).execute(query="абракадабра").data[0]["content"] == HOME

    def test_same_fact_in_other_words_is_not_stored_twice(self, session) -> None:
        self.remember(session, HOME)
        again = self.remember(session, "Город пользователя: Валенсия, Испания")
        assert again["stored"] is False and session.memory.count() == 1

    def test_changed_fact_replaces_the_old_one(self, session) -> None:
        self.remember(session, HOME)
        answer = self.remember(session, "Пользователь переехал в Мадрид")
        assert answer["stored"] is False and answer["similar"][0]["content"] == HOME
        self.remember(session, "Пользователь живёт в Мадриде", replace_id=answer["similar"][0]["id"])
        assert [e.content for e in session.memory.search()] == ["Пользователь живёт в Мадриде"]

    def test_other_people_and_opposites_are_different_facts(self, session) -> None:
        self.remember(session, HOME)
        self.remember(session, "Брат живёт в Валенсии", force=True)
        self.remember(session, "Пользователь любит кофе")
        assert self.remember(session, "Пользователь не любит кофе")["stored"] is False  # asks: replace?
        assert session.memory.count() == 3

    def test_city(self) -> None:
        assert city_in(HOME)[0] in ("Валенсия", "Валенсии")
        assert city_in("Город пользователя: Валенсия, Испания") == ["Валенсия"]
        assert city_in("Lives in New York, USA") == ["New York"] and city_in("Любит Испанию") == []

    def test_weather_without_a_city_uses_memory(self, session) -> None:
        reg = ToolRegistry()
        register_weather_tools(reg, session)
        tool = reg.get("weather")
        assert isinstance(tool, WeatherTool)
        asked: list[str] = []

        def get(_url, params):
            asked.append(params.get("name", ""))
            return {"results": []}

        tool._get = get
        assert "Не знаю город" in tool.execute().error
        session.memory.store(MemoryEntry("Брат живёт в Мадриде", importance=MemoryImportance.HIGH))
        assert "Не знаю город" in tool.execute().error
        session.memory.store(MemoryEntry(HOME))
        tool.execute()
        assert asked and asked[0].startswith("Валенси")
