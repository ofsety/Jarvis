"""Names for Telegram contacts, composed messages, voice messages, opening chats."""

from __future__ import annotations

import threading
import time
from types import SimpleNamespace

import pytest

pytest.importorskip("pymorphy3")

from assistant.memory.contacts import ContactStore  # noqa: E402
from assistant.memory.database import Database  # noqa: E402
from assistant.tools.base import ToolPermission  # noqa: E402
from assistant.tools.memory_tools import ContactForgetTool, ContactSaveTool  # noqa: E402
from assistant.tools.messaging import (  # noqa: E402
    RecipientResolver,
    TelegramOpenChatTool,
    TelegramSendTool,
    TelegramSendVoiceTool,
    TelegramVoiceRecordTool,
    VoiceRecorder,
)
from assistant.tools.telegram_service import Peer  # noqa: E402
from assistant.voice.voice_note import VoiceNoteStore, trim_silence, waveform  # noqa: E402


class FakeTG:
    def __init__(self) -> None:
        self.peers = [Peer(10, "Andy K", "andy_k"), Peer(11, "Мама", ""), Peer(12, "Семья", "", "group")]
        self.sent: list = []
        self.voices: list = []

    def ready(self):
        return True

    def status(self):
        return "ready"

    def dialogs(self, limit=200, refresh=False):
        return self.peers

    def lookup_username(self, username):
        u = username.lstrip("@").lower()
        return next((p for p in self.peers if p.username.lower() == u), None)

    def peer_by_id(self, peer_id):
        return next((p for p in self.peers if p.id == peer_id), None)

    def send(self, peer_id, text):
        self.sent.append((peer_id, text))
        return 1

    def send_voice(self, peer_id, path, seconds, wave):
        self.voices.append((peer_id, path, seconds, len(wave)))
        return 2


@pytest.fixture
def session(tmp_path):
    db = Database(tmp_path / "m.db")
    yield SimpleNamespace(contacts=ContactStore(db))
    db.close()


def speech_pcm(seconds: float, pause_at: float | None = None) -> bytes:
    import numpy as np

    t = np.arange(int(16000 * seconds)) / 16000
    x = (np.sin(2 * np.pi * 220 * t) * 6000).astype(np.int16)
    if pause_at is not None:
        x[int(pause_at * 16000): int((pause_at + 1.0) * 16000)] = 0
    return bytes(32000) + x.tobytes() + bytes(64000)  # 1 s of silence before, 2 s after


# --- names --------------------------------------------------------------------------

class TestNames:
    def test_inflected_name_finds_the_contact(self, session) -> None:
        session.contacts.add("Андрей", "telegram", "@andy_k")
        session.contacts.add("Аня", "telegram", "@anya")
        for said in ("Андрею", "Андрея", "Андреем", "андрей"):
            assert [c.username for c in session.contacts.resolve(said, "telegram")] == ["@andy_k"], said
        assert [c.name for c in session.contacts.resolve("Ане", "telegram")] == ["Аня"]

    def test_save_stores_the_nominative_and_lists_aliases(self, session) -> None:
        tool = ContactSaveTool(session)
        res = tool.execute(name="Андрею", app="телеграм", username="@andy_k")
        assert res.is_success and res.data["name"] == "Андрей" and res.data["app"] == "telegram"
        res = tool.execute(name="Андрюха", app="telegram", username="andy_k")
        assert sorted(res.data["all_names_for_this_handle"]) == ["Андрей", "Андрюха"]

    def test_forget(self, session) -> None:
        c = session.contacts.add("Андрей", "telegram", "@andy_k")
        assert ContactForgetTool(session).execute(id=c.id).is_success
        assert session.contacts.list() == []

    def test_saved_name_is_used_when_sending(self, session) -> None:
        tg = FakeTG()
        tool = TelegramSendTool(RecipientResolver(tg, session))
        # first time: by nick; the result tells the model how to remember the name
        res = tool.execute(recipient="@andy_k", text="Привет")
        assert res.is_success and res.data["contact_saved"] is False and "@andy_k" in res.data["save_hint"]
        # «этого человека зовут Андрей» -> contact_save; then «напиши Андрею»
        ContactSaveTool(session).execute(name="Андрей", app="telegram", username="@andy_k")
        args = {"recipient": "Андрею", "text": "Как дела?"}
        assert tool.confirm_phrase(args) == "Отправляем Андрею в Телеграм: «Как дела?»?"
        assert "Андрей — Andy K (@andy_k)" in tool.risk_note(args)
        res = tool.execute(**args)
        assert res.is_success and tg.sent[-1] == (10, "Как дела?") and "save_hint" not in res.data

    def test_chat_without_username_is_saved_by_id(self, session) -> None:
        tg = FakeTG()
        tool = TelegramSendTool(RecipientResolver(tg, session))
        res = tool.execute(recipient="Мама", text="Привет")
        assert "id:11" in res.data["save_hint"]
        ContactSaveTool(session).execute(name="Мамуля", app="telegram", username="id:11")
        tool.resolver.forget("Мамуля")
        assert tool.execute(recipient="Мамуля", text="Как ты?").is_success and tg.sent[-1] == (11, "Как ты?")

    def test_send_tool_tells_the_model_to_compose(self) -> None:
        assert "«Привет! Как дела?»" in TelegramSendTool.description

    def test_prompt_rules(self) -> None:
        from assistant.agent.guides import guides_for

        prompt = guides_for(["telegram_send"])  # travels with the Telegram tools
        assert "этого человека зовут Андрей" in prompt and "telegram_voice_record" in prompt
        assert "«Привет! Как дела?»" in prompt and "«Кружок»" in prompt

    def test_slang_selects_messaging_tools(self) -> None:
        from assistant.tools.selection import select_groups

        for phrase in ("запиши гску андрею", "отправь кружок маме", "позвони брату", "спроси у мамы как дела",
                       "этого человека зовут андрей"):
            assert "messaging" in select_groups(phrase), phrase


# --- voice messages -------------------------------------------------------------------

class FakeLoop:
    running = True

    def __init__(self, pcm: bytes) -> None:
        self.pcm = pcm
        self.calls: list = []

    def record(self, **kw):
        self.calls.append(kw)
        return self.pcm

    def transcribe(self, pcm):
        return "Привет, перезвони вечером"


def test_trim_and_waveform() -> None:
    pcm = speech_pcm(2.0)
    trimmed = trim_silence(pcm)
    assert 2.0 <= len(trimmed) / 32000 <= 2.7  # speech + 0.2 s before + 0.4 s after
    wave = waveform(trimmed)
    assert len(wave) == 100 and max(wave) == 31
    assert trim_silence(bytes(32000)) == b""


def test_record_then_send_voice(session, tmp_path) -> None:
    tg = FakeTG()
    session.contacts.add("Андрей", "telegram", "@andy_k")
    resolver = RecipientResolver(tg, session)
    store = VoiceNoteStore(tmp_path / "notes")
    recorder = VoiceRecorder()
    record = TelegramVoiceRecordTool(resolver, store, recorder)
    assert "голосовой активации" in record.blocked_reason({"recipient": "Андрею"})
    recorder.loop = FakeLoop(speech_pcm(3.0))
    assert record.blocked_reason({"recipient": "Андрею"}) is None
    res = record.execute(recipient="Андрею")
    assert res.is_success and res.data["transcript"] == "Привет, перезвони вечером"
    note = store.get(res.data["voice_note_id"])
    assert note.path.read_bytes()[:4] == b"OggS" and 3.0 <= note.seconds <= 3.7

    send = TelegramSendVoiceTool(resolver, store)
    assert send.permission is ToolPermission.HIGH
    args = {"recipient": "Андрею", "voice_note_id": note.id}
    assert send.confirm_phrase(args) == \
        f"Отправляем Андрею голосовое на {round(note.seconds)} сек? Там: «Привет, перезвони вечером»."
    assert "Расшифровка" in send.risk_note(args)
    assert send.execute(**args).is_success
    assert tg.voices == [(10, str(note.path), note.seconds, 100)]
    assert not note.path.exists() and send.blocked_reason(args)  # sent: the file is gone


def test_silence_is_not_sent(session, tmp_path) -> None:
    recorder = VoiceRecorder()
    recorder.loop = FakeLoop(bytes(64000))
    session.contacts.add("Андрей", "telegram", "@andy_k")
    tool = TelegramVoiceRecordTool(RecipientResolver(FakeTG(), session), VoiceNoteStore(tmp_path), recorder)
    res = tool.execute(recipient="Андрей")
    assert not res.is_success and "не услышана" in res.error


def test_open_chat_for_a_call_or_a_circle(session) -> None:
    opened: list[str] = []
    session.contacts.add("Андрей", "telegram", "@andy_k")
    tool = TelegramOpenChatTool(RecipientResolver(FakeTG(), session), opener=opened.append)
    res = tool.execute(recipient="Андрею", purpose="video_note")
    assert res.is_success and opened == ["tg://resolve?domain=andy_k"] and "камеру" in res.data["note"]
    res = tool.execute(recipient="Мама", purpose="call")
    assert opened[-1] == "tg://user?id=11" and "трубкой" in res.data["note"]
    assert tool.blocked_reason({"recipient": "Семья"})  # a group without a link


# --- recording through the listener ------------------------------------------------------

def test_long_capture_survives_pauses() -> None:
    from assistant.voice.wakeword import FRAME, ListenerCore, WakeConfig

    core = ListenerCore(WakeConfig())
    core.listen_now(8.0, "voice_note", end_silence_ms=3000, max_phrase_s=180)
    frame = bytes(FRAME * 2)
    events = []
    pattern = [1.0] * 20 + [0.0] * 20 + [1.0] * 20 + [0.0] * 40  # 1.6 s pause inside, then 3.2 s
    for i, p in enumerate(pattern):
        events += core.process(frame, 0.0, p, now=i * 0.08)
    kinds = [e[0] for e in events]
    assert kinds.count("utterance") == 1
    utterance = next(e for e in events if e[0] == "utterance")
    assert utterance[2] == "voice_note" and len(utterance[1]) >= 60 * FRAME * 2


def test_hands_free_record_returns_the_phrase() -> None:
    from assistant.voice.hands_free import HandsFreeLoop

    class Listener:
        on_event = None
        calls: list = []

        def start(self):
            self.on_event(("ready",))

        def stop(self):
            pass

        def listen_now(self, seconds, source="continuation", end_silence_ms=None, max_phrase_s=None):
            self.calls.append((source, end_silence_ms, max_phrase_s))
            threading.Timer(0.05, lambda: self.on_event(("utterance", b"\x01\x00" * 800, source))).start()

    channel = SimpleNamespace(is_speaking=False, stop_speaking=lambda: None, speak=lambda *a, **k: None,
                              stt=SimpleNamespace(), set_player=lambda p: None)
    agent = SimpleNamespace(process_message=lambda t: SimpleNamespace(response=""), cancel=lambda: None)
    listener = Listener()
    loop = HandsFreeLoop(agent, channel, listener, cues=False)
    loop.start()
    try:
        t0 = time.monotonic()
        pcm = loop.record(max_s=60, end_silence_ms=3000)
        assert pcm == b"\x01\x00" * 800 and time.monotonic() - t0 < 2
        assert listener.calls[-1] == ("voice_note", 3000, 60)
    finally:
        loop.stop()


def test_saved_name_is_found_by_nick_too(session) -> None:
    session.contacts.add("Андрей", "telegram", "@andy_k")
    tool = TelegramSendTool(RecipientResolver(FakeTG(), session))
    assert tool.confirm_phrase({"recipient": "@andy_k", "text": "Йо"}) == "Отправляем Андрею в Телеграм: «Йо»?"


def test_refused_action_is_not_asked_again() -> None:
    import json

    from assistant.agent.core import AgentCore
    from assistant.tools.base import Tool, ToolStatus

    asked: list = []

    class Send(Tool):
        name = "send_x"
        description = "x"
        permission = ToolPermission.HIGH
        parameters = {"type": "object", "properties": {"to": {"type": "string"}}}

        def execute(self, **kw):
            raise AssertionError("must not run")

    agent = AgentCore.__new__(AgentCore)  # only the tool-execution path is needed
    from assistant.tools.permissions import PermissionManager
    from assistant.tools.registry import ToolRegistry

    agent._registry = ToolRegistry()
    agent._registry.register(Send())
    agent._permission_manager = PermissionManager(confirmation_callback=lambda r: asked.append(r) or False)
    agent._session = None
    agent._cancel_event = threading.Event()
    agent._permission_requests = []
    agent._refused = {}
    args = json.dumps({"to": "andy"})
    agent._current_request = "напиши энди"
    assert agent._execute_tool("send_x", args).status is ToolStatus.PERMISSION_DENIED
    assert agent._execute_tool("send_x", args).status is ToolStatus.PERMISSION_DENIED  # retry in the same turn
    agent._current_request = "этого человека зовут Андрей"
    res = agent._execute_tool("send_x", args)
    assert "уже отказался" in res.error and len(asked) == 1  # not asked again
    agent._current_request = "всё-таки отправь"
    agent._execute_tool("send_x", args)
    assert len(asked) == 2  # the user asked again in words


def test_saved_messages_as_recipient(session) -> None:
    tg = FakeTG()
    tg.peers.append(Peer(99, "Igor", "me"))  # FakeTG.lookup_username("me") -> self
    tool = TelegramSendTool(RecipientResolver(tg, session))
    assert tool.confirm_phrase({"recipient": "себе", "text": "тест"}) == "Отправляем в «Избранное» в Телеграм: «тест»?"
    assert tool.execute(recipient="в избранное", text="тест").is_success and tg.sent[-1] == (99, "тест")
