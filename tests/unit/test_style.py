"""Reply style («фильтры общения»): prompt, tool, voice turns, persistence."""
from __future__ import annotations

import tomllib
from types import SimpleNamespace

import pytest

from assistant.agent.style import VOICE_TURN_NOTE, ReplyStyle, apply_change
from assistant.tools.style_tool import ReplyStyleTool


class TestReplyStyle:
    def test_defaults_and_prompt(self) -> None:
        p = ReplyStyle().prompt()
        assert "СТИЛЬ ОБЩЕНИЯ" in p and "на «ты»" in p
        assert "В чате: Отвечай по делу" in p and "Голосом: Отвечай очень коротко" in p
        assert "без markdown" in p  # spoken answers are listened to

    def test_unknown_values_fall_back(self) -> None:
        s = ReplyStyle.from_config({"length": "huge", "tone": "business", "address": "vy", "extra": 1})
        assert (s.length, s.tone, s.address) == ("normal", "business", "vy")
        assert "деловой" in s.prompt() and "на «вы»" in s.prompt()

    def test_custom_rules_are_cleaned_and_capped(self) -> None:
        s = ReplyStyle(custom="  без   эмодзи\n" + "x" * 2000).normalized()
        assert s.custom.startswith("без эмодзи x") and len(s.custom) == 600
        assert "Правила пользователя: без эмодзи" in s.prompt()

    def test_apply_change(self) -> None:
        new, errors = apply_change(ReplyStyle(), {"length": "short", "address": "vy", "tone": None})
        assert errors == [] and (new.length, new.address, new.tone) == ("short", "vy", "friendly")
        _, errors = apply_change(ReplyStyle(), {"tone": "angry"})
        assert errors and "tone" in errors[0]


class TestReplyStyleTool:
    def test_change_and_show(self) -> None:
        box = {"style": ReplyStyle()}
        tool = ReplyStyleTool(lambda: box["style"], lambda s: box.__setitem__("style", s))
        assert tool.execute().data["style"]["length"] == "normal"
        res = tool.execute(length="short", voice_length="short", custom="не извиняйся")
        assert res.is_success and box["style"].length == "short" and box["style"].custom == "не извиняйся"
        bad = tool.execute(address="maybe")
        assert not bad.is_success and box["style"].address == "ty"

    def test_tool_is_low_risk(self) -> None:
        from assistant.tools.base import ToolPermission

        assert ReplyStyleTool(ReplyStyle, lambda s: None).permission == ToolPermission.LOW


@pytest.fixture()
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_CONFIG_FILE", str(tmp_path / "jarvis.toml"))
    from assistant.app import build_app

    a = build_app(db_path=tmp_path / "a.db", migrate_chats=False, system_tools=False)
    yield a
    a.close()


class TestAppStyle:
    def test_style_in_system_prompt_and_tool_registered(self, app) -> None:
        assert "СТИЛЬ ОБЩЕНИЯ" in app.session.system_prompt
        assert "reply_style" in app.registry.list_names()
        offered = [spec.get("name") or spec.get("function", {}).get("name") for spec in app.registry.get_specs(context="привет как дела")]
        assert "reply_style" in offered  # a core tool: offered whatever the topic

    def test_set_style_applies_and_persists(self, app, tmp_path) -> None:
        app.set_style(ReplyStyle(length="detailed", address="vy"))
        assert "Отвечай развёрнуто" in app.session.system_prompt
        assert "на «вы»" in app.agent._config.system_prompt
        saved = tomllib.loads((tmp_path / "jarvis.toml").read_text(encoding="utf-8"))
        assert saved["style"]["length"] == "detailed" and saved["style"]["address"] == "vy"

    def test_saved_style_is_loaded_on_start(self, tmp_path, monkeypatch) -> None:
        cfg_file = tmp_path / "jarvis.toml"
        cfg_file.write_text('[style]\nlength = "short"\ntone = "business"\n', encoding="utf-8")
        monkeypatch.setenv("JARVIS_CONFIG_FILE", str(cfg_file))
        from assistant.app import build_app

        a = build_app(db_path=tmp_path / "b.db", migrate_chats=False, system_tools=False)
        try:
            assert a.style.length == "short" and "деловой" in a.session.system_prompt
        finally:
            a.close()

    def test_voice_turn_gets_the_voice_note(self, app) -> None:
        from assistant.agent.context import ContextBuilder

        seen: list[str] = []

        class Capture:
            name = "fake:m"
            model = "m"
            capabilities = SimpleNamespace(context_window=16000, max_input_tokens=16000, supports_tools=True)

        app.session.ensure_conversation()
        builder = ContextBuilder(app.session)
        app.agent.set_channel("voice")
        seen.append(builder.build(Capture(), [], query="который час").messages[0].content)
        app.agent.set_channel("text")
        seen.append(builder.build(Capture(), [], query="который час").messages[0].content)
        assert VOICE_TURN_NOTE in seen[0] and VOICE_TURN_NOTE not in seen[1]


def test_hands_free_marks_the_turn_as_voice() -> None:
    import threading
    import time

    from assistant.voice.hands_free import HandsFreeLoop

    channels: list[str] = []

    class Agent:
        def set_channel(self, ch):
            channels.append(ch)

        def process_message(self, text):
            channels.append("process")
            return SimpleNamespace(response="")

        def cancel(self):
            pass

    class Listener:
        on_event = None

        def start(self):
            self.on_event(("ready",))

        def stop(self):
            pass

        def listen_now(self, *a, **k):
            pass

    channel = SimpleNamespace(stt=SimpleNamespace(transcribe=lambda wav, **k: SimpleNamespace(text="привет", error="")),
                              is_speaking=False, stop_speaking=lambda: None)
    listener = Listener()
    loop = HandsFreeLoop(Agent(), channel, listener, cues=False)
    loop.start()
    listener.on_event(("utterance", b"\x00\x00", "wake"))
    end = time.time() + 5
    while len(channels) < 3 and time.time() < end:
        time.sleep(0.01)
    loop.stop()
    assert channels == ["voice", "process", "text"]
    assert threading.active_count() >= 1
