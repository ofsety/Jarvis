"""The guided connection: the keys file, hints, keys used without a restart."""
from __future__ import annotations

import json
import os

import pytest

pytest.importorskip("PySide6")

from assistant.config import setup
from assistant.config.secrets import ApiKey, SecretStore
from assistant.llm.base import AuthError, ProviderUnavailable, RateLimited
from assistant.llm.keypool import KeyPool, KeyStatus
from tests.unit.test_qt_gui import gui_app, qapp  # noqa: F401 - fixtures
from tests.unit.test_web_ui import call, window  # noqa: F401 - fixture

GROQ = "gsk_" + "testkey0" * 5
HASH = "0123456789abcdef" * 2


def save(path, text: str) -> None:
    """Like Notepad; the time of the file always moves on."""
    before = path.stat().st_mtime_ns if path.exists() else 0
    path.write_text(text, encoding="utf-8")
    os.utime(path, ns=(before + 10**9, before + 10**9))


@pytest.fixture
def fresh(window):  # noqa: F811
    """A window of somebody who has just installed Jarvis."""
    path = window.app.providers.secrets.path
    save(path, "")
    window.watch_keys()
    path.unlink()
    window.watch_keys()
    return window, path


def state_of(w, service: str) -> dict:
    return next(s for s in call(w, "setup")["services"] if s["id"] == service)


def test_template_has_an_empty_line_for_everything(tmp_path) -> None:
    path = tmp_path / "new" / "secrets.env"
    setup.prepare_file(path)
    text = path.read_text(encoding="utf-8")
    assert all(f"\n{name}=\n" in text for name in setup.NAMES)
    store = SecretStore(path, environ={})
    assert not store.summary() and not setup.hints(path) and not setup.telegram_filled(path)


def test_existing_file_keeps_every_byte(tmp_path) -> None:
    path = tmp_path / "secrets.env"
    mine = f"# мои ключи\r\nGROQ_API_KEY_2=\"{GROQ}\"\r\nOTHER=1".encode()
    path.write_bytes(mine)
    setup.prepare_file(path)
    once = path.read_bytes()
    assert once.startswith(mine) and b"GROQ_API_KEY_1" not in once and b"NVIDIA_API_KEY_1=" in once
    setup.prepare_file(path)
    assert path.read_bytes() == once
    assert SecretStore(path, environ={}).keys("GROQ")[0].reveal() == GROQ


def test_unreadable_file_is_left_alone(tmp_path) -> None:
    path = tmp_path / "secrets.env"
    path.write_bytes("GROQ_API_KEY_1=ключ".encode("utf-16"))
    before = path.read_bytes()
    setup.prepare_file(path)
    assert path.read_bytes() == before and "file" in setup.hints(path)


@pytest.mark.parametrize(("text", "where", "says"), [
    (f"GROQ_API_KEY_1=\n{GROQ}\n", "groq", "GROQ_API_KEY_1"),
    (f"CARTESIA_API_KEY_1={GROQ}\n", "cartesia", "Groq"),
    ("TELEGRAM_API_ID=abc\n", "telegram", "TELEGRAM_API_ID"),
    (f"TELEGRAM_API_HASH={HASH}\n", "telegram", "TELEGRAM_API_ID"),
    ("TELEGRAM_API_ID=123\nTELEGRAM_API_HASH=short\n", "telegram", "TELEGRAM_API_HASH"),
])
def test_mistakes_are_explained_without_the_value(tmp_path, text, where, says) -> None:
    path = tmp_path / "secrets.env"
    path.write_text(text, encoding="utf-8")
    found = setup.hints(path)
    assert says in found[where]
    assert "testkey" not in str(found) and HASH not in str(found)


def test_right_file_has_no_hints(tmp_path) -> None:
    path = tmp_path / "secrets.env"
    path.write_text(f"GROQ_API_KEY_1 = '{GROQ}'\nTELEGRAM_API_ID=123\nTELEGRAM_API_HASH={HASH}\n", encoding="utf-8")
    assert setup.hints(path) == {} and setup.telegram_filled(path)


def test_pool_keeps_the_health_of_known_keys() -> None:
    a, b, c = (ApiKey("GROQ", i, f"key-number-{i}") for i in (1, 2, 3))
    pool = KeyPool("GROQ", [a, b])
    model = pool.scoped("m")
    pool.mark_invalid(pool.states[1], AuthError("no", status=401))
    pool.refresh([b, c])
    for p in (pool, model):
        assert [s.key for s in p.states] == [b, c]
        assert [s.status for s in p.states] == [KeyStatus.INVALID, KeyStatus.OK]
    assert [s.key for s in model.candidates()] == [c]


def test_saved_key_works_without_a_restart(fresh) -> None:
    w, path = fresh
    d = call(w, "setup")
    assert d["first"] and d["needs_key"] and not d["filled"]
    assert call(w, "home")["needs_key"]
    assert "groq:openai/gpt-oss-120b" not in w.app.model_options()
    save(path, f"GROQ_API_KEY_1={GROQ}\n")
    w.watch_keys()
    assert ("keys", {}) in w.pushed
    assert w.app.model_options()[0] == "groq:openai/gpt-oss-120b"
    assert w.app.agent.router.select_provider([]).name == "groq:openai/gpt-oss-120b"
    d = call(w, "setup")
    assert not d["needs_key"] and not d["first"] and d["filled"] == ["GROQ_API_KEY_1"]
    assert GROQ not in json.dumps(d)


@pytest.mark.parametrize(("answer", "state"), [
    (None, "ok"), (AuthError("no", status=401), "bad"), (RateLimited("wait", status=429), "limit"),
    (ProviderUnavailable("no network"), "offline")])
def test_key_is_checked_once_and_the_answer_is_shown(fresh, monkeypatch, answer, state) -> None:
    w, path = fresh
    save(path, f"GROQ_API_KEY_1={GROQ}\n")
    assert state_of(w, "groq")["state"] == "new"

    def ask(service, key, providers):
        if answer is not None:
            raise answer

    monkeypatch.setattr(setup, "_ask", ask)
    w.api.setup_check("groq")
    assert state_of(w, "groq")["state"] == state
    assert w.app.providers.pool("groq").has_usable_key() is (state != "bad")
    save(path, f"GROQ_API_KEY_1={GROQ}2\n")           # corrected: a new key, a new check
    assert state_of(w, "groq")["state"] == "new"


def test_wizard_opens_by_itself_only_until_it_was_finished(fresh) -> None:
    w, _ = fresh
    call(w, "setup.done")
    d = call(w, "setup")
    assert d["needs_key"] and not d["first"]


def test_file_opens_in_notepad(fresh, monkeypatch) -> None:
    import subprocess

    w, path = fresh
    opened = []
    monkeypatch.setattr(subprocess, "Popen", lambda args, **_k: opened.append(args))
    call(w, "setup.file")
    assert opened == [["notepad.exe", str(path)]] and path.is_file()


def test_telegram_login_speaks_plainly(tmp_path) -> None:
    from assistant.tools.telegram_service import TelegramError, TelegramService

    class PhoneCodeInvalidError(Exception):
        pass

    async def go():
        raise PhoneCodeInvalidError("The phone code entered was invalid (caused by SignInRequest)")

    service = TelegramService(path=tmp_path / "t.session")
    with pytest.raises(TelegramError, match="Код не подошёл"):
        service._run(go)
