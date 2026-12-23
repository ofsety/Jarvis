"""Offscreen smoke tests of the PySide6 GUI with fake LLMs (no network)."""
from __future__ import annotations

import os
import threading
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets")

from assistant.agent.core import AgentConfig, AgentCore  # noqa: E402
from assistant.agent.session import Session  # noqa: E402
from assistant.app import App, register_tools  # noqa: E402
from assistant.config.providers import load_config  # noqa: E402
from assistant.config.secrets import SecretStore  # noqa: E402
from assistant.core.events import EventBus  # noqa: E402
from assistant.llm.base import Capabilities, LLMProvider, LLMResponse, Message, ProviderUnavailable  # noqa: E402
from assistant.llm.factory import build_providers  # noqa: E402
from assistant.llm.router import DefaultRouter, RouterConfig  # noqa: E402
from assistant.memory.database import Database  # noqa: E402
from assistant.memory.models import MemoryEntry, MemoryType  # noqa: E402
from assistant.tools.registry import ToolRegistry  # noqa: E402

SECRET = "gsk_gui_test_secret_value_1234567890"


class Echo(LLMProvider):
    def __init__(self, name: str, fail: bool = False) -> None:
        self.name = name
        self.model = name
        self.fail = fail
        self.capabilities = Capabilities(supports_tools=True, context_window=16000, max_input_tokens=16000)

    def generate(self, messages, tools=(), cancel=None):
        if self.fail:
            raise ProviderUnavailable("down")
        return LLMResponse(Message("assistant", f"эхо: {messages[-1].content}"))


@pytest.fixture(scope="module")
def qapp():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture()
def gui_app(tmp_path, monkeypatch, qapp):
    monkeypatch.setenv("JARVIS_CONFIG_FILE", str(tmp_path / "absent.toml"))
    secrets_file = tmp_path / "secrets.env"
    secrets_file.write_text(f"GROQ_API_KEY_1={SECRET}\n", encoding="utf-8")
    cfg = load_config()
    cfg.raw["llm"]["chain"] = ["groq:openai/gpt-oss-120b", "nvidia:nvidia/nemotron-3-ultra-550b-a55b"]
    providers = build_providers(cfg, SecretStore(secrets_file, environ={}))
    db = Database(tmp_path / "gui.db")
    events = EventBus(db)
    session = Session.open(db, events, system_prompt="SYSTEM")
    router = DefaultRouter(RouterConfig(primary_provider="fake:a", fallback_providers=["fake:b"]))
    router.register_provider(Echo("fake:a", fail=True))
    router.register_provider(Echo("fake:b"))
    registry = ToolRegistry()
    register_tools(registry, session, system_tools=False)
    agent = AgentCore(router, registry=registry, session=session, config=AgentConfig(system_prompt="SYSTEM"))
    app = App(agent=agent, session=session, events=events, providers=providers, db=db, registry=registry,
              config=cfg)
    yield app
    app.close()
    # Closed windows still take part in every restyle: drop them for real.
    from PySide6.QtCore import QEvent

    for w in qapp.topLevelWidgets():
        w.hide()
        w.deleteLater()
    qapp.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def wait_until(qapp, cond, timeout=10.0):
    end = time.time() + timeout
    while time.time() < end:
        qapp.processEvents()
        if cond():
            return True
        time.sleep(0.02)
    return False


def test_window_builds_all_sections(gui_app, qapp) -> None:
    from assistant.ui_qt.window import SECTIONS, MainWindow

    w = MainWindow(gui_app)
    assert w.stack.count() == len(SECTIONS) == len(set(SECTIONS))  # no duplicate sections
    for name in SECTIONS:
        w.section(name)
        qapp.processEvents()
    w.close()


def test_providers_page_masks_keys(gui_app, qapp) -> None:
    from assistant.ui_qt.window import MainWindow

    w = MainWindow(gui_app)
    w.section("AI-провайдеры")
    page = w.providers
    page.refresh()
    assert page.chain.rowCount() == 2
    cells = [page.keys.item(r, c).text() for r in range(page.keys.rowCount())
             for c in range(page.keys.columnCount()) if page.keys.item(r, c)]
    assert "GROQ #1" in cells
    assert all(SECRET not in c for c in cells)
    statuses = {page.chain.item(r, 1).text(): page.chain.item(r, 2).text() for r in range(2)}
    assert statuses["nvidia:nvidia/nemotron-3-ultra-550b-a55b"] == "no_keys"
    w.close()


def test_chat_roundtrip_with_failover(gui_app, qapp) -> None:
    from assistant.ui_qt.window import MainWindow

    w = MainWindow(gui_app)
    w.chat.input.setPlainText("Привет")
    w.chat.send()
    assert w.chat.busy  # GUI thread was not blocked by the request
    assert wait_until(qapp, lambda: not w.chat.busy)
    assert "эхо: Привет" in w.chat.view.toPlainText()
    assert "fake:b" in w.chat.status.text()
    assert w.chat.list.count() == 1
    # Activity page got the provider-switch events through the bridge.
    assert wait_until(qapp, lambda: any(e.kind == "api_error" for e in w.activity._events))
    w.close()


def test_memory_page_lists_and_deletes(gui_app, qapp, monkeypatch) -> None:
    from assistant.ui_qt.window import MainWindow

    gui_app.session.memory.store(MemoryEntry("Любит короткие ответы", MemoryType.PREFERENCE))
    w = MainWindow(gui_app)
    w.section("Память")
    w.memory.tabs.setCurrentIndex(1)
    w.memory.refresh()
    assert w.memory.mem_table.rowCount() == 1
    w.memory.mem_table.selectRow(0)
    monkeypatch.setattr("assistant.ui_qt.pages.memory.ask", lambda *a, **k: True)
    w.memory._mem_delete()
    assert w.memory.mem_table.rowCount() == 0
    w.close()


def test_events_from_worker_thread_reach_gui(gui_app, qapp) -> None:
    from assistant.ui_qt.window import MainWindow

    w = MainWindow(gui_app)
    t = threading.Thread(target=lambda: gui_app.events.publish("compaction", "сжато 10 сообщений"))
    t.start()
    t.join()
    assert wait_until(qapp, lambda: any(e.message == "сжато 10 сообщений" for e in w.activity._events))
    w.close()


def test_permission_dialog_marshalled_to_gui_thread(gui_app, qapp, monkeypatch) -> None:
    from assistant.tools.base import ToolPermission
    from assistant.tools.permissions import PermissionRequest
    from assistant.ui_qt.bridge import PermissionAsker

    asker = PermissionAsker()
    shown_on: list[bool] = []

    def fake_show(pending):
        shown_on.append(threading.current_thread() is threading.main_thread())
        pending.answer = True
        pending.done.set()

    monkeypatch.setattr(asker, "_show", fake_show)
    asker._ask.disconnect()
    asker._ask.connect(fake_show)
    answers: list[bool] = []
    req = PermissionRequest("move_file", ToolPermission.MEDIUM, {"source": "a", "destination": "b"}, "move")
    worker = threading.Thread(target=lambda: answers.append(asker(req)))
    worker.start()
    assert wait_until(qapp, lambda: answers)
    worker.join()
    assert answers == [True] and shown_on == [True]


def test_describe_request_redacts(gui_app) -> None:
    from assistant.tools.base import ToolPermission
    from assistant.tools.permissions import PermissionRequest
    from assistant.ui_qt.bridge import describe_request

    text = describe_request(PermissionRequest("run_command", ToolPermission.HIGH,
                                              {"command": f"curl -H 'Authorization: Bearer {SECRET}'"}, "cmd"))
    assert "run_command" in text and SECRET not in text


class FakeLoop:
    """Stands in for HandsFreeLoop: reports states from a worker thread."""

    def __init__(self, on_state, on_level, on_exchange, wake_enabled=True, **_):
        self.on_state, self.on_level, self.on_exchange = on_state, on_level, on_exchange
        self.wake_enabled = wake_enabled
        self.activations = []
        self.running = False
        self.continuation_s = 0.0
        self.stopped = threading.Event()

    def start(self):
        self.running = True

        def work():
            self.on_state("armed", "")
            self.on_level(1500)
            self.on_exchange("user", "Сколько времени?")
            self.on_exchange("assistant", "Десять часов.")
        threading.Thread(target=work, daemon=True).start()

    def stop(self):
        self.running = False
        self.stopped.set()
        self.on_state("off", "")

    def activate(self, source="hotkey"):
        self.activations.append(source)

    def set_wake_enabled(self, on):
        self.wake_enabled = on


def test_hands_free_toggle_marshals_signals(gui_app, qapp, monkeypatch) -> None:
    from assistant.ui_qt.pages.voice import VoicePage
    import assistant.voice.wakeword as ww

    monkeypatch.setattr(ww, "ensure_models", lambda *a, **k: None)
    made = []
    monkeypatch.setattr(App, "hands_free", lambda self, **cb: made.append(FakeLoop(**cb)) or made[-1])
    monkeypatch.setattr("assistant.ui_qt.pages.voice.save_user_overrides", lambda data: None)
    page = VoicePage(gui_app)
    page.start_hands_free()
    assert wait_until(qapp, lambda: "Jarvis: Десять часов." in page.hf_log.text())
    assert page.hf is made[0] and made[0].running
    assert page.level.value() == 1500
    assert "Выключить" in page.hf_btn.text()
    assert made[0].wake_enabled is True
    page.stop_hands_free()
    assert wait_until(qapp, lambda: made[0].stopped.is_set())
    assert page.hf is None and "Включить" in page.hf_btn.text()
    # Hotkey with the wake word off: the loop starts in hotkey-only mode and listens.
    page.activate_listening("hotkey")
    assert wait_until(qapp, lambda: len(made) == 2 and made[1].activations == ["hotkey"])
    assert made[1].wake_enabled is False and not page.wake_on
    page.activate_listening("hotkey")  # already running: no second loop
    assert len(made) == 2 and made[1].activations == ["hotkey", "hotkey"]
    # Turning the wake word on reuses the running loop.
    page.start_hands_free()
    assert made[1].wake_enabled is True and len(made) == 2
    page.shutdown()


class FakeTelegram:
    def __init__(self):
        self.state = "logged_out"
        self.calls = []

    def status(self):
        return self.state

    def me(self):
        return "Игорь (@igor)"

    def request_code(self, phone):
        self.calls.append(("code", phone))

    def submit_code(self, code):
        self.calls.append(("sign_in", code))
        return "password_needed"

    def submit_password(self, password):
        self.calls.append(("password", "***" if password else ""))
        self.state = "ready"

    def logout(self):
        self.state = "logged_out"


def test_telegram_login_panel(qapp) -> None:
    from assistant.ui_qt.pages.telegram_panel import TelegramPanel

    svc = FakeTelegram()
    panel = TelegramPanel(svc)
    panel.show()
    assert wait_until(qapp, lambda: panel.phone.isVisible())
    assert not panel.code.isVisible() and not panel.password.isVisible()
    panel.phone.setText("+7 900 000-00-00")
    panel._request_code()
    assert wait_until(qapp, lambda: panel.code.isVisible())
    panel.code.setText("12345")
    panel._submit_code()
    assert wait_until(qapp, lambda: panel.password.isVisible())
    assert panel.code.text() == ""  # the code is not kept in the field
    panel.password.setText("secret-2fa")
    panel._submit_password()
    assert wait_until(qapp, lambda: "Игорь" in panel.status.text())
    assert panel.password.text() == "" and not panel.phone.isVisible()
    assert svc.calls == [("code", "+7 900 000-00-00"), ("sign_in", "12345"), ("password", "***")]
    panel._logout()
    assert wait_until(qapp, lambda: panel.phone.isVisible())
    panel.close()


def test_tools_page_with_desktop_tools(gui_app, qapp) -> None:
    from assistant.tools.messaging import register_messaging_tools
    from assistant.tools.terminal import register_terminal_tools
    from assistant.ui_qt.pages.tools import ToolsPage

    register_terminal_tools(gui_app.registry)
    register_messaging_tools(gui_app.registry, gui_app.session, service=FakeTelegram())
    page = ToolsPage(gui_app)
    names = [page.table.item(r, 0).text() for r in range(page.table.rowCount())]
    assert "bash_run" in names and "telegram_send" in names
    row = names.index("bash_run")
    assert page.table.item(row, 2).text().startswith("по действию")
    assert page.telegram is not None


def test_confirm_goes_to_voice_inside_a_voice_turn(gui_app, qapp) -> None:
    from types import SimpleNamespace

    from assistant.tools.base import ToolPermission
    from assistant.tools.permissions import PermissionRequest
    from assistant.ui_qt.window import MainWindow

    w = MainWindow(gui_app)
    asked: list[str] = []
    dialogs: list[str] = []
    w.asker = lambda req: dialogs.append(req.tool_name) or True
    in_turn = {"v": True}
    w.voice.hf = SimpleNamespace(in_turn=lambda: in_turn["v"],
                                 confirm=lambda q: asked.append(q) or True)
    events: list[str] = []
    gui_app.events.subscribe(lambda ev: events.append(getattr(ev, "kind", "")))
    req = PermissionRequest("telegram_send", ToolPermission.HIGH, {}, "send", spoken="Отправить маме «привет»?")
    assert w.confirm(req) is True
    assert asked == ["Отправить маме «привет»?"] and dialogs == []
    assert "permission" in events  # the voice answer is logged in the event journal
    in_turn["v"] = False  # typed in the chat: the usual dialog
    assert w.confirm(req) is True and dialogs == ["telegram_send"]
    w.voice.hf = None
    w.close()


# --- Home (dashboard) and Chat are separate pages ------------------------------------

def test_home_is_the_landing_page_and_has_no_chat(gui_app, qapp) -> None:
    from assistant.ui_qt.pages.chat import ChatPage
    from assistant.ui_qt.window import SECTIONS, MainWindow

    w = MainWindow(gui_app)
    assert SECTIONS[:2] == ("Главная", "Чат")
    assert w.stack.currentWidget() is w.home
    # the dashboard holds no conversation view or input
    assert not w.home.findChildren(ChatPage)
    assert not w.home.findChildren(QtWidgets.QTextBrowser)
    assert not w.home.findChildren(QtWidgets.QPlainTextEdit)
    assert w.chat.findChildren(QtWidgets.QTextBrowser)
    w.close()


def test_switching_pages_keeps_the_conversation(gui_app, qapp) -> None:
    from assistant.ui_qt.window import MainWindow

    w = MainWindow(gui_app)
    w.section("Чат")
    w.chat.send("привет")
    assert wait_until(qapp, lambda: not w.chat.busy)
    cid = gui_app.session.conversation_id
    w.chat.input.setPlainText("черновик")
    for name in ("Главная", "Голос", "Настройки", "Чат"):
        w.section(name)
        qapp.processEvents()
    assert gui_app.session.conversation_id == cid
    assert w.chat.input.toPlainText() == "черновик"
    assert "эхо: привет" in w.chat.view.toPlainText()
    w.close()


def test_quick_action_asks_in_chat(gui_app, qapp) -> None:
    from assistant.ui_qt.pages.home import QUICK_ACTIONS
    from assistant.ui_qt.window import MainWindow

    w = MainWindow(gui_app)
    label, prompt = QUICK_ACTIONS[1]
    w.home.ask.emit(prompt)
    assert w.stack.currentWidget() is w.chat
    assert wait_until(qapp, lambda: not w.chat.busy)
    assert f"эхо: {prompt}" in w.chat.view.toPlainText()
    w.home.new_chat.emit()
    assert "эхо" not in w.chat.view.toPlainText()
    w.close()


def test_model_selector_is_shared(gui_app, qapp) -> None:
    from assistant.ui_qt.window import MainWindow

    w = MainWindow(gui_app)
    ref = "groq:openai/gpt-oss-120b"
    assert ref in gui_app.model_options()
    w.home.models.setCurrentIndex(w.home.models.findData(ref))
    assert w.chat.models.currentData() == ref  # the chat header follows
    cfg = gui_app.agent.router._config
    assert cfg.primary_provider == ref
    w.chat.models.setCurrentIndex(w.chat.models.findData(""))  # auto again
    assert w.home.models.currentData() == "" and gui_app.model_choice == ""
    assert cfg.primary_provider == gui_app.providers.chain[0].provider.name
    w.close()


def test_accent_is_shared_and_saved(gui_app, qapp, tmp_path) -> None:
    import os

    from assistant.ui_qt.window import MainWindow

    w = MainWindow(gui_app)
    w.ui.set_accent("#2ec4b6")
    assert wait_until(qapp, lambda: "#2ec4b6" in qapp.styleSheet())  # applied once the picker settles
    assert w.chat.accent == "#2ec4b6" and w.home.scene.accent == "#2ec4b6"
    saved = open(os.environ["JARVIS_CONFIG_FILE"], encoding="utf-8").read()
    assert "#2ec4b6" in saved
    w.ui.set_visual("none")
    assert not w.home.scene.isVisibleTo(w.home)
    w.close()


def test_activity_reaches_both_pages(gui_app, qapp) -> None:
    from assistant.ui_qt.window import MainWindow

    w = MainWindow(gui_app)
    w.voice.listening_state.emit("speaking")
    assert w.chat.state_text.text() == "Говорю"
    assert w.home.state_label.text() == "Говорю…" and w.home.scene.state == "speaking"
    w.close()


def test_home_helpers(gui_app) -> None:
    from datetime import datetime

    from assistant.ui_qt.pages.home import greeting, quota_rows, replies_today

    assert greeting(datetime(2026, 1, 1, 8)) == "Доброе утро"
    assert greeting(datetime(2026, 1, 1, 21)) == "Добрый вечер"
    groq = next(q for q in quota_rows(gui_app) if q["provider"] == "groq")
    assert groq["keys"] == 1 and groq["ok"] == 1
    assert replies_today(gui_app) == {}


def test_tool_line_links_files() -> None:
    import json

    from assistant.ui_qt.pages.chat import tool_line

    line = tool_line("file_find", json.dumps({"status": "success", "data": {"path": r"C:\Docs\отчёт за год.pdf"}},
                                             ensure_ascii=False))
    assert "📎" in line and "file:///C:/Docs/" in line and "✔" in line
    assert "✖" in tool_line("x", json.dumps({"status": "error", "error": "boom"}))


def test_describe_request_shows_every_argument() -> None:
    from assistant.tools.base import ToolPermission
    from assistant.tools.permissions import PermissionRequest
    from assistant.ui_qt.bridge import describe_request

    text = describe_request(PermissionRequest(
        "telegram_send", ToolPermission.HIGH,
        {"to": "@andrey", "text": "<b>Привет</b>", "silent": True, "odd_key": [1, 2]}, "Отправка"))
    assert "Кому: @andrey" in text and "Текст: <b>Привет</b>" in text
    assert "silent: да" in text and "odd_key: [1, 2]" in text and "риск: высокий" in text
    long = describe_request(PermissionRequest("telegram_send", ToolPermission.HIGH, {"text": "а" * 4000}, "x"))
    assert "показано 2500 знаков" in long  # a cut is never silent
