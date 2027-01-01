"""The spare model on this computer: what fits, the download, a short prompt, the last place in the chain."""
from __future__ import annotations

import json
import threading

import pytest

pytest.importorskip("PySide6")

from assistant.agent import core
from assistant.config import local_model as lm
from assistant.config.local_model import Computer
from assistant.i18n import catalog
from assistant.llm.base import ProviderError
from assistant.llm.ollama import OllamaProvider
from assistant.tools.reminders import ReminderStore, ReminderTool
from tests.unit.test_qt_gui import gui_app, qapp  # noqa: F401 - fixtures
from tests.unit.test_web_ui import call, window  # noqa: F401 - fixture


@pytest.mark.parametrize(("ram", "vram", "cores", "model"), [
    (4, 0, 2, None), (7.8, 0, 4, lm.SMALL), (15.7, 2, 4, lm.SMALL), (31, 0, 4, lm.SMALL), (31, 0, 12, lm.MEDIUM),
    (16, 4, 6, lm.MEDIUM), (16, 8, 8, lm.LARGE), (32, 12, 8, lm.HUGE)])
def test_model_fits_the_hardware(ram, vram, cores, model) -> None:
    assert lm.recommend(Computer(ram, vram, cores, 100)) == model


def test_download_reports_progress_and_can_be_stopped(monkeypatch) -> None:
    closed = []

    def lines(url, payload, **_k):
        try:
            yield {"status": "pulling", "digest": "a", "total": 1_400_000_000, "completed": 700_000_000}
            yield {"status": "pulling", "digest": "a", "total": 1_400_000_000, "completed": 1_400_000_000}
            yield {"status": "success"}
        finally:
            closed.append(payload["model"])

    monkeypatch.setattr(lm, "post_json_lines", lines)
    seen, stop = [], threading.Event()
    assert lm.pull("http://x", lm.SMALL, seen.append, stop) and seen == [50, 99]
    assert lm.pull("http://x", lm.SMALL, lambda _p: stop.set(), stop) is False
    assert closed == [lm.SMALL.id] * 2
    monkeypatch.setattr(lm, "post_json_lines", lambda *_a, **_k: (x for x in [{"error": "no such model"}]))
    with pytest.raises(ProviderError):
        lm.pull("http://x", lm.SMALL, seen.append, threading.Event())


def test_another_size_of_the_model_is_not_the_model(monkeypatch) -> None:
    monkeypatch.setattr("assistant.llm.ollama.get_json", lambda *_a, **_k: {"models": [{"name": "qwen3:4b"}]})
    assert OllamaProvider("qwen3:4b").is_available() and not OllamaProvider("qwen3:1.7b").is_available()


def test_local_model_is_last_and_saved(window) -> None:  # noqa: F811
    from assistant.config.providers import user_config_path

    app = window.app
    app.use_local_model("qwen3:8b")
    app.use_local_model("qwen3:1.7b")
    assert app.config.chain[-1] == "ollama:qwen3:1.7b"
    assert [r for r in app.config.chain if r.startswith("ollama:")] == ["ollama:qwen3:1.7b"]
    assert "ollama:qwen3:1.7b" in user_config_path().read_text(encoding="utf-8")
    router = app.agent.router
    assert router._config.fallback_providers[-1] == "ollama:qwen3:1.7b" != router._config.primary_provider
    chain = list(app.providers.llm_providers)[::-1]
    app.agent._order_for_speed(chain)
    assert chain[-1].name == "ollama:qwen3:1.7b"


def test_small_model_gets_a_short_prompt_with_the_everyday_tools(window) -> None:  # noqa: F811
    app = window.app
    app.use_local_model("qwen3:1.7b")
    local = app.providers.llm_providers[-1]
    agent, session = app.agent, app.session
    session.ensure_conversation()
    from assistant.llm.base import Message

    for i in range(12):
        session.record(Message("user", f"вопрос {i} " + "слово " * 60))
        session.record(Message("assistant", "ответ " * 60))
    session.record(Message("user", "Поставь таймер"))
    agent._current_request = "Поставь таймер"
    specs = agent._local_specs(agent._build_tool_specs(app.registry.get_specs()))
    assert specs[0].name == "reminder" and len(specs) <= len(core.LOCAL_TOOLS) + core.LOCAL_TOPIC_MAX
    messages = agent._messages_for(local, specs)
    assert messages[0].content.startswith(core.LOCAL_PROMPT) and messages[-1].content == "Поставь таймер"
    assert len([m for m in messages if m.role == "user"]) <= 3
    assert core.LOCAL_PROMPT in catalog("es", "app")


def test_reminder_without_an_action_is_still_set(tmp_path) -> None:
    tool = ReminderTool(ReminderStore(tmp_path / "r.json"))
    result = tool.execute(in_minutes=5, text="Чай")
    assert result.is_success and [r.text for r in tool.store.list()] == ["Чай"]
    assert tool.short_answer(result).startswith("Готово. Чай: ")
    assert tool.execute().data["reminders"] and not tool.short_answer(tool.execute())


@pytest.fixture
def pc(window, monkeypatch):  # noqa: F811
    """A computer with 16 GB; the test says what Ollama has."""
    have = {"models": None}
    monkeypatch.setattr(lm, "computer", lambda: Computer(16, 2, 4, 100))
    monkeypatch.setattr(lm, "models", lambda _url: have["models"])
    monkeypatch.setattr(lm, "program", lambda: None)
    window.app.use_local_model("qwen3:1.7b")
    return window, have


def test_states_of_the_guide(pc, monkeypatch) -> None:
    w, have = pc
    assert w.api.local()["state"] == "absent"
    monkeypatch.setattr(lm, "program", lambda: "ollama.exe")
    assert w.api.local()["state"] == "stopped"
    have["models"] = ["gemma3:1b"]
    d = w.api.local()
    assert d["state"] == "empty" and d["model"] == "qwen3:1.7b" and d["room"]

    def pull(_url, model, progress, _stop):
        progress(40)
        assert w.api.local()["state"] == "pulling" and w.api.local()["percent"] == 40
        have["models"].append(model.id)
        return True

    monkeypatch.setattr(lm, "pull", pull)
    w.api.local_install()
    assert w.api.local()["state"] == "ready"
    monkeypatch.setattr(lm, "computer", lambda: Computer(4, 0, 2, 100))
    have["models"] = []
    assert w.api.local()["state"] == "weak"


def test_failed_download_is_explained(pc, monkeypatch) -> None:
    w, have = pc
    have["models"] = []

    def pull(*_a):
        raise ProviderError("network")

    monkeypatch.setattr(lm, "pull", pull)
    w.api.local_install()
    d = w.api.local()
    assert d["state"] == "empty" and "ещё раз" in d["error"]


def test_offers_can_be_put_off_and_stay_away(pc, monkeypatch) -> None:
    w, have = pc

    class Service:
        out = True

        def signed_out(self):
            return self.out

    service = Service()
    monkeypatch.setattr(w.app, "telegram", lambda: service)
    assert w.api.offers() == ["telegram", "local"]
    call(w, "offers.later", "telegram")
    assert w.api.offers() == ["local"] and w.app.config.raw["ui"]["later"] == ["telegram"]
    have["models"] = ["qwen3:1.7b"]
    assert w.api.offers() == []
    service.out, w.app.config.raw["ui"]["later"] = False, []
    assert w.api.offers() == [] and json.dumps(w.api.local())
