"""Claude Code integration and Telegram messaging (no network, no real CLI)."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from assistant.memory.contacts import ContactStore
from assistant.memory.database import Database
from assistant.tools import _proc
from assistant.tools.base import ToolPermission, ToolStatus
from assistant.tools.claude_code import (
    ClaudeCodeTool,
    ClaudeSessionsTool,
    encode_project,
    list_sessions,
    sessions_dir,
)
from assistant.tools.messaging import (
    RecipientResolver,
    TelegramChatsTool,
    TelegramReadTool,
    TelegramSendTool,
    register_messaging_tools,
)
from assistant.tools.permissions import PermissionManager
from assistant.tools.registry import ToolRegistry
from assistant.tools.telegram_service import Peer, TelegramService, match_peers

# --- Claude Code -------------------------------------------------------------------

def make_session(home: Path, project: Path, sid: str, title: str, prompt: str, mtime: float) -> Path:
    d = home / "projects" / encode_project(project)
    d.mkdir(parents=True, exist_ok=True)
    f = d / f"{sid}.jsonl"
    lines = [
        {"type": "session-owner", "sessionId": sid},
        {"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": prompt}]}},
        {"type": "assistant", "message": {"content": "ok"}},
        {"type": "ai-title", "aiTitle": title, "sessionId": sid},
    ]
    f.write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in lines), encoding="utf-8")
    import os
    os.utime(f, (mtime, mtime))
    return f


@pytest.fixture
def claude_env():
    # Short base paths: the encoded project name is as long as the path itself
    # and pytest's tmp_path would push the session file past MAX_PATH.
    import shutil
    import tempfile

    base = Path(tempfile.mkdtemp(prefix="cc"))
    home = base / "h"
    project = base / "Рс" / "P"
    project.mkdir(parents=True)
    make_session(home, project, "11111111-aaaa-bbbb-cccc-000000000001", "Старая задача", "Почини тесты", 1000)
    make_session(home, project, "22222222-aaaa-bbbb-cccc-000000000002", "Голосовой режим", "Добавь wake word", 2000)
    yield home, project
    shutil.rmtree(base, ignore_errors=True)


class TestClaudeSessions:
    def test_encode(self) -> None:
        assert encode_project(r"c:\Users\me\OneDrive\Рабочий стол\Project") == \
            "c--Users-me-OneDrive--------------Project"

    def test_case_insensitive_dir(self, claude_env) -> None:
        home, project = claude_env
        upper = Path(str(project)[0].upper() + str(project)[1:])
        assert sessions_dir(upper, home) is not None

    def test_list_newest_first(self, claude_env) -> None:
        home, project = claude_env
        sessions = list_sessions(project, home=home)
        assert [s["title"] for s in sessions] == ["Голосовой режим", "Старая задача"]
        assert sessions[0]["first_prompt"] == "Добавь wake word"
        res = ClaudeSessionsTool(home=home).execute(project=str(project))
        assert res.is_success and len(res.data["sessions"]) == 2

    def test_no_sessions(self, tmp_path) -> None:
        res = ClaudeSessionsTool(home=tmp_path / "none").execute(project=str(tmp_path))
        assert res.is_success and res.data["sessions"] == [] and res.data["note"]


def claude_runner(payload: dict | None = None, code: int = 0):
    calls = []

    def run(argv, **kw):
        calls.append({"argv": list(argv), **kw})
        out = json.dumps(payload if payload is not None else {
            "type": "result", "subtype": "success", "is_error": False, "result": "План: 1) … 2) …",
            "session_id": "22222222-aaaa-bbbb-cccc-000000000002", "num_turns": 3, "duration_ms": 4200,
            "permission_denials": []})
        return _proc.ProcResult(code, out, "")
    run.calls = calls
    return run


class TestClaudeCode:
    def test_resume_specific_session_plan(self, claude_env) -> None:
        home, project = claude_env
        run = claude_runner()
        tool = ClaudeCodeTool(runner=run, claude="claude.exe", home=home)
        res = tool.execute(project=str(project), prompt="Что осталось сделать?",
                           session="11111111-aaaa-bbbb-cccc-000000000001")
        assert res.is_success and res.data["answer"].startswith("План")
        argv = run.calls[0]["argv"]
        assert argv[:3] == ["claude.exe", "-p", "Что осталось сделать?"]
        assert argv[argv.index("--permission-mode") + 1] == "plan"
        assert argv[argv.index("--resume") + 1] == "11111111-aaaa-bbbb-cccc-000000000001"
        assert argv[argv.index("--output-format") + 1] == "json"
        assert Path(run.calls[0]["cwd"]) == project.resolve()
        assert run.calls[0]["stdin"] == ""

    def test_last_and_new_and_fork(self, claude_env, tmp_path) -> None:
        home, project = claude_env
        run = claude_runner()
        tool = ClaudeCodeTool(runner=run, claude="claude", home=home)
        tool.execute(project=str(project), prompt="x")  # default: last
        tool.execute(project=str(project), prompt="x", session="new")
        tool.execute(project=str(project), prompt="x", session="last", fork=True)
        a, b, c = (call["argv"] for call in run.calls)
        assert "--continue" in a and "--resume" not in a
        assert "--continue" not in b and "--resume" not in b and "--fork-session" not in b
        assert "--continue" in c and "--fork-session" in c
        # a project without sessions: "last" falls back to a new one
        empty = tmp_path / "empty"
        empty.mkdir()
        tool.execute(project=str(empty), prompt="x")
        assert "--continue" not in run.calls[-1]["argv"]

    def test_edit_mode_is_high(self, claude_env) -> None:
        home, project = claude_env
        run = claude_runner()
        tool = ClaudeCodeTool(runner=run, claude="claude", home=home)
        args = {"project": str(project), "prompt": "исправь баг", "mode": "edit"}
        assert tool.permission_for(args) is ToolPermission.HIGH
        assert "изменять файлы" in tool.risk_note(args)
        assert tool.permission_for({**args, "mode": "plan"}) is ToolPermission.MEDIUM
        tool.execute(**args)
        argv = run.calls[0]["argv"]
        assert argv[argv.index("--permission-mode") + 1] == "acceptEdits"
        assert "bypassPermissions" not in argv

    def test_unknown_or_bad_session(self, claude_env) -> None:
        home, project = claude_env
        run = claude_runner()
        tool = ClaudeCodeTool(runner=run, claude="claude", home=home)
        assert not tool.execute(project=str(project), prompt="x", session="deadbeef-0000").is_success
        assert not tool.execute(project=str(project), prompt="x", session="--dangerously").is_success
        assert run.calls == []

    def test_error_payload(self, claude_env) -> None:
        home, project = claude_env
        tool = ClaudeCodeTool(runner=claude_runner({"is_error": True, "result": "Not logged in"}, 1),
                              claude="claude", home=home)
        res = tool.execute(project=str(project), prompt="x")
        assert not res.is_success and "Not logged in" in res.error

    def test_confirmation_shows_task(self, claude_env) -> None:
        home, project = claude_env
        reg = ToolRegistry()
        reg.register(ClaudeCodeTool(runner=claude_runner(), claude="claude", home=home))
        seen = []
        pm = PermissionManager(confirmation_callback=lambda r: seen.append(r) or True)
        res, _ = reg.execute_with_permission(name="claude_code", permission_manager=pm,
                                             project=str(project), prompt="Объясни архитектуру")
        assert res.is_success and "Объясни архитектуру" in seen[0].description


# --- Telegram ------------------------------------------------------------------------

class FakeTG:
    def __init__(self, ready: bool = True) -> None:
        self._ready = ready
        self.peers = [
            Peer(1, "Андрей Петров", "andrey_p"), Peer(2, "Андрей Сидоров", "sid_a"),
            Peer(3, "Мама", ""), Peer(4, "Рабочий чат", "", "group"), Peer(5, "Ольга", "olga_k"),
        ]
        self.sent: list[tuple[int, str]] = []

    def ready(self) -> bool:
        return self._ready

    def status(self) -> str:
        return "ready" if self._ready else "logged_out"

    def dialogs(self, limit: int = 200, refresh: bool = False):
        return self.peers

    def lookup_username(self, username: str):
        u = username.lstrip("@").lower()
        return next((p for p in self.peers if p.username.lower() == u), None)

    def send(self, peer_id: int, text: str) -> int:
        self.sent.append((peer_id, text))
        return 777

    def read(self, peer_id: int, limit: int = 15):
        return [{"date": "2026-12-22 10:00", "from": "Мама", "text": "Позвони"}]


@pytest.fixture
def contacts(tmp_path):
    db = Database(tmp_path / "m.db")
    store = ContactStore(db)
    yield SimpleNamespace(contacts=store)
    db.close()


class TestResolver:
    def test_match_peers(self) -> None:
        peers = FakeTG().peers
        assert [p.id for p in match_peers(peers, "мама")] == [3]
        assert [p.id for p in match_peers(peers, "Андрею")] == [1, 2]  # inflection, two people
        assert [p.id for p in match_peers(peers, "андрей петров")] == [1]
        assert [p.id for p in match_peers(peers, "@olga_k")] == [5]
        assert match_peers(peers, "") == []

    def test_ambiguous_is_refused(self, contacts) -> None:
        r = RecipientResolver(FakeTG(), contacts)
        target, error = r.resolve("Андрею")
        assert target is None and "несколько" in error and "Петров" in error and "Сидоров" in error

    def test_contact_disambiguates(self, contacts) -> None:
        contacts.contacts.add("Андрей", "telegram", "@sid_a")
        target, error = RecipientResolver(FakeTG(), contacts).resolve("Андрею")
        assert error == "" and target.peer.id == 2 and target.via == "telethon"

    def test_two_contacts_same_name(self, contacts) -> None:
        contacts.contacts.add("Андрей", "telegram", "@andrey_p")
        contacts.contacts.add("Андрей", "telegram", "@sid_a")
        target, error = RecipientResolver(FakeTG(), contacts).resolve("Андрей")
        assert target is None and "неоднозначен" in error

    def test_unknown(self, contacts) -> None:
        target, error = RecipientResolver(FakeTG(), contacts).resolve("Виктор")
        assert target is None and "не найден" in error

    def test_contact_username_missing_in_telegram(self, contacts) -> None:
        contacts.contacts.add("Вася", "telegram", "@nobody_here")
        target, error = RecipientResolver(FakeTG(), contacts).resolve("Вася")
        assert target is None and "@nobody_here" in error

    def test_fallback_without_login(self, contacts) -> None:
        contacts.contacts.add("Ольга", "telegram", "olga_k")
        r = RecipientResolver(FakeTG(ready=False), contacts)
        target, error = r.resolve("Ольге")
        assert error == "" and target.via == "link" and target.username == "olga_k"
        assert "Ольга" in target.display and "@olga_k" in target.display
        target, error = r.resolve("Мама")  # no contact, no login: cannot know who it is
        assert target is None and "@username" in error


class TestTelegramTools:
    def _registry(self, service, contacts):
        reg = ToolRegistry()
        register_messaging_tools(reg, contacts, service=service)
        return reg

    def test_send_confirms_recipient_and_text(self, contacts) -> None:
        tg = FakeTG()
        reg = self._registry(tg, contacts)
        seen = []
        pm = PermissionManager(confirmation_callback=lambda r: seen.append(r) or True)
        res, _ = reg.execute_with_permission(name="telegram_send", permission_manager=pm,
                                             recipient="Мама", text="Буду в 8")
        assert res.is_success and res.data["sent"] and tg.sent == [(3, "Буду в 8")]
        assert seen[0].permission is ToolPermission.HIGH
        assert "Кому: Мама" in seen[0].description and "«Буду в 8»" in seen[0].description

    def test_denied_sends_nothing(self, contacts) -> None:
        tg = FakeTG()
        reg = self._registry(tg, contacts)
        pm = PermissionManager(confirmation_callback=lambda r: False)
        res, _ = reg.execute_with_permission(name="telegram_send", permission_manager=pm,
                                             recipient="Мама", text="x")
        assert res.status is ToolStatus.PERMISSION_DENIED and tg.sent == []

    def test_ambiguous_never_asks_never_sends(self, contacts) -> None:
        tg = FakeTG()
        reg = self._registry(tg, contacts)
        asked = []
        pm = PermissionManager(confirmation_callback=lambda r: asked.append(r) or True)
        res, _ = reg.execute_with_permission(name="telegram_send", permission_manager=pm,
                                             recipient="Андрей", text="Привет")
        assert res.status is ToolStatus.PERMISSION_DENIED and "Уточните" in res.error
        assert asked == [] and tg.sent == []

    def test_no_ui_means_no_send(self, contacts) -> None:
        tg = FakeTG()
        reg = self._registry(tg, contacts)
        res, _ = reg.execute_with_permission(name="telegram_send", permission_manager=PermissionManager(),
                                             recipient="Мама", text="x")
        assert res.status is ToolStatus.PERMISSION_DENIED and tg.sent == []

    def test_link_fallback(self, contacts) -> None:
        contacts.contacts.add("Ольга", "telegram", "@olga_k")
        opened, clip = [], []
        tool = TelegramSendTool(RecipientResolver(FakeTG(ready=False), contacts),
                                opener=opened.append, clipboard=lambda t: clip.append(t) or True)
        note = tool.risk_note({"recipient": "Ольга", "text": "Привет"})
        assert "отправите сами" in note
        res = tool.execute(recipient="Ольга", text="Привет")
        assert res.is_success and res.data["sent"] is False and res.data["copied"]
        assert opened == ["tg://resolve?domain=olga_k"] and clip == ["Привет"]

    def test_empty_or_long_text(self, contacts) -> None:
        tool = TelegramSendTool(RecipientResolver(FakeTG(), contacts))
        assert tool.blocked_reason({"recipient": "Мама", "text": "  "})
        assert tool.blocked_reason({"recipient": "Мама", "text": "x" * 5000})

    def test_chats_and_read(self, contacts) -> None:
        tg = FakeTG()
        chats = TelegramChatsTool(tg).execute(query="андрей").data["chats"]
        assert [c["id"] for c in chats] == [1, 2]
        read = TelegramReadTool(RecipientResolver(tg, contacts))
        assert read.permission is ToolPermission.MEDIUM
        assert "облачному" in read.risk_note({"chat": "Мама"})
        assert read.execute(chat="Мама").data["messages"][0]["text"] == "Позвони"

    def test_not_logged_in(self, contacts) -> None:
        tg = FakeTG(ready=False)
        assert not TelegramChatsTool(tg).execute().is_success
        assert "войти" in TelegramReadTool(RecipientResolver(tg, contacts)).blocked_reason({"chat": "Мама"})


# --- TelegramService (Telethon wrapper) ---------------------------------------------

class Secrets:
    def __init__(self, values):
        self.values = values

    def get(self, name, default=""):
        return self.values.get(name, default)


HASH = "0123456789abcdef0123456789abcdef"


class TestTelegramService:
    def test_status_not_configured(self, tmp_path) -> None:
        svc = TelegramService(Secrets({}), tmp_path / "t.session")
        assert svc.status() == "not_configured"
        assert TelegramService(Secrets({"TELEGRAM_API_ID": "12", "TELEGRAM_API_HASH": "short"}),
                               tmp_path / "t.session").credentials() is None

    def test_status_logged_out_without_session_file(self, tmp_path) -> None:
        pytest.importorskip("telethon")
        svc = TelegramService(Secrets({"TELEGRAM_API_ID": "12345", "TELEGRAM_API_HASH": HASH}),
                              tmp_path / "t.session")
        assert svc.credentials() == (12345, HASH)
        assert svc.status() == "logged_out"

    def test_hash_is_registered_for_redaction(self, tmp_path) -> None:
        from assistant.config.secrets import registered_secrets

        TelegramService(Secrets({"TELEGRAM_API_ID": "1", "TELEGRAM_API_HASH": HASH}), tmp_path / "s").credentials()
        assert HASH in registered_secrets()

    def test_login_flow_with_2fa(self, tmp_path) -> None:
        pytest.importorskip("telethon")
        from telethon.errors import SessionPasswordNeededError

        class FakeClient:
            def __init__(self):
                self.authorized = False
                self.calls = []

            def is_connected(self):
                return True

            async def is_user_authorized(self):
                return self.authorized

            async def send_code_request(self, phone):
                self.calls.append(("code", phone))
                return SimpleNamespace(phone_code_hash="H")

            async def sign_in(self, phone=None, code=None, *, password=None, phone_code_hash=None):
                self.calls.append(("sign_in", phone, code, password, phone_code_hash))
                if password is None:
                    raise SessionPasswordNeededError(request=None)
                self.authorized = True

            async def iter_dialogs(self, limit=200):
                entity = SimpleNamespace(username="mama")
                yield SimpleNamespace(id=3, name="Мама", entity=entity, unread_count=2, is_user=True,
                                      is_channel=False, is_group=False)

            async def get_input_entity(self, peer):
                return peer

            async def send_message(self, entity, text):
                self.calls.append(("send", entity, text))
                return SimpleNamespace(id=99)

        client = FakeClient()
        svc = TelegramService(Secrets({"TELEGRAM_API_ID": "1", "TELEGRAM_API_HASH": HASH}), tmp_path / "t.session")
        svc._client = client
        (tmp_path / "t.session").write_bytes(b"")
        assert svc.status() == "logged_out"
        svc.request_code("+7 900 000-00-00")
        assert client.calls[0] == ("code", "+79000000000")
        assert svc.submit_code("12345") == "password_needed"
        svc.submit_password("pw")
        assert svc.status() == "ready"
        assert [p.as_dict() for p in svc.dialogs()] == [
            {"id": 3, "name": "Мама", "username": "mama", "type": "user", "unread": 2}]
        assert svc.send(3, "Привет") == 99
        svc.shutdown()

    def test_bad_phone(self, tmp_path) -> None:
        svc = TelegramService(Secrets({}), tmp_path / "t.session")
        from assistant.tools.telegram_service import TelegramError

        with pytest.raises(TelegramError):
            svc.request_code("abc")


class TestArgumentNamedName:
    """Regression: a tool parameter called "name" collided with the registry's own."""

    def test_registry_arguments_dict(self, contacts) -> None:
        from assistant.tools.memory_tools import register_memory_tools

        contacts.contacts.add("Андрей", "telegram", "@sid_a")
        reg = ToolRegistry()
        register_memory_tools(reg, contacts)
        res, _ = reg.execute_with_permission(name="contact_find", permission_manager=PermissionManager(),
                                             arguments={"name": "Андрей"})
        assert res.is_success, res.error

    def test_agent_calls_tool_with_name_argument(self, tmp_path) -> None:
        from assistant.agent.core import AgentConfig, AgentCore
        from assistant.agent.session import Session
        from assistant.core.events import EventBus
        from assistant.llm.base import Capabilities, LLMProvider, LLMResponse, Message, ToolCall
        from assistant.llm.router import DefaultRouter, RouterConfig
        from assistant.tools.memory_tools import register_memory_tools

        class Script(LLMProvider):
            name = "fake:s"
            model = "s"
            capabilities = Capabilities(supports_tools=True, context_window=16000, max_input_tokens=16000)

            def __init__(self):
                self.step = 0

            def generate(self, messages, tools=(), cancel=None):
                self.step += 1
                if self.step == 1:
                    return LLMResponse(Message("assistant", "", tool_calls=(
                        ToolCall("c1", "contact_find", json.dumps({"name": "Андрей"})),)))
                return LLMResponse(Message("assistant", f"нашёл: {messages[-1].content[:400]}"))

        db = Database(tmp_path / "a.db")
        events = EventBus(db)
        session = Session.open(db, events, system_prompt="S")
        session.contacts.add("Андрей", "telegram", "@sid_a")
        router = DefaultRouter(RouterConfig(primary_provider="fake:s"))
        router.register_provider(Script())
        reg = ToolRegistry()
        register_memory_tools(reg, session)
        agent = AgentCore(router, registry=reg, session=session, config=AgentConfig(system_prompt="S"))
        result = agent.process_message("кто такой Андрей?")
        assert result.success and "sid_a" in result.response
        db.close()

    def test_denial_message_says_user_declined(self) -> None:
        from assistant.tools.terminal import BashRunTool

        reg = ToolRegistry()
        reg.register(BashRunTool(bash_path="bash"))
        res, _ = reg.execute_with_permission(name="bash_run", permission_manager=PermissionManager(
            confirmation_callback=lambda r: False), arguments={"command": "rm -rf build"})
        assert "отклонил" in res.error
        res, _ = reg.execute_with_permission(name="bash_run", permission_manager=PermissionManager(),
                                             arguments={"command": "rm -rf build"})
        assert "окна подтверждения нет" in res.error
