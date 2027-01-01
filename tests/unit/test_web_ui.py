"""Web interface: bridge whitelist, page data, usage chart, appearance, static files."""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone

import pytest

pytest.importorskip("PySide6")

from assistant.memory.database import Database
from assistant.ui_web import STATIC, stats, theme
from assistant.ui_web.api import ApiError, WebApi, scene_state, state_text, tool_view
from assistant.ui_web.theme import Look
from tests.unit.test_qt_gui import gui_app, qapp  # noqa: F401 - fixtures


@pytest.fixture
def window(gui_app, qapp):  # noqa: F811
    from assistant.ui_qt.window import MainWindow

    w = MainWindow(gui_app)
    w.api = WebApi(w)
    w.pushed = []
    w.api.pages.append(lambda kind, data: w.pushed.append((kind, data)))
    w.ui.activity.connect(lambda _s: w.api.push_state())
    w.chat.updated.connect(w.api.request_finished)
    yield w
    w.close()


def call(w, name, *args):
    out, err = [], []
    w.api.call(name, list(args), out.append, err.append)
    assert not err, err
    return out[0] if out else None


def wait_idle(w, qapp, seconds=8):  # noqa: F811
    end = datetime.now() + timedelta(seconds=seconds)
    while w.chat.busy and datetime.now() < end:
        qapp.processEvents()
    assert not w.chat.busy


# --- usage chart -------------------------------------------------------------

def _log(db, when: datetime, model="groq:a", tokens=(10, 5)):
    db.execute("INSERT INTO usage_log (created_at, model, input_tokens, output_tokens) VALUES (?,?,?,?)",
               (when.astimezone(timezone.utc).isoformat(timespec="seconds"), model, *tokens))
    db.commit()


@pytest.mark.parametrize("period, buckets, step", [("day", 24, "hour"), ("week", 7, "day"), ("month", 30, "day")])
def test_usage_buckets(tmp_path, period, buckets, step) -> None:
    db = Database(tmp_path / "u.db")
    now = datetime(2026, 12, 23, 14, 30)
    for hours in (0, 1, 1, 30, 24 * 20, 24 * 90):
        _log(db, now - timedelta(hours=hours))
    data = stats.usage(db, period, now)
    assert len(data["points"]) == buckets and data["step"] == step
    assert data["total"] == {"day": 3, "week": 4, "month": 5}[period]
    assert sum(p["value"] for p in data["points"]) == data["total"]
    assert data["points"][-1]["value"] == (1 if period == "day" else 3)
    assert data["tokens"] == data["total"] * 15


@pytest.mark.parametrize("days, step", [(10, "day"), (100, "week"), (500, "month")])
def test_usage_all_time_picks_its_step_and_loses_nothing(tmp_path, days, step) -> None:
    db = Database(tmp_path / "u.db")
    now = datetime(2026, 12, 23, 14, 30)
    for d in range(0, days, 3):
        _log(db, now - timedelta(days=d), "m1" if d % 2 else "m2")
    data = stats.usage(db, "all", now)
    assert data["step"] == step
    assert data["total"] == len(range(0, days, 3)) == sum(p["value"] for p in data["points"])
    assert len(data["points"]) <= 46


def test_usage_empty_and_unknown_period(tmp_path) -> None:
    db = Database(tmp_path / "u.db")
    assert stats.usage(db, "all")["total"] == 0
    assert stats.usage(db, "'; DROP TABLE usage_log")["range"] == "week"


def test_old_answers_are_counted_after_migration(tmp_path) -> None:
    from assistant.memory import database as d

    path = tmp_path / "old.db"
    current, d.SCHEMA_VERSION = d.SCHEMA_VERSION, 2
    migrations = dict(d.MIGRATIONS)
    d.MIGRATIONS.pop(3)
    try:
        db = Database(path)
        db.execute("INSERT INTO messages (conversation_id, seq, role, model, created_at) "
                   "VALUES ('c', 1, 'assistant', 'groq:a', '2026-12-01T10:00:00+00:00')")
        db.execute("INSERT INTO messages (conversation_id, seq, role, created_at) "
                   "VALUES ('c', 2, 'user', '2026-12-01T10:00:00+00:00')")
        db.commit()
        db.close()
    finally:
        d.SCHEMA_VERSION = current
        d.MIGRATIONS.update(migrations)
    db = Database(path)
    assert db.schema_version == 3
    assert [tuple(r) for r in db.execute("SELECT model, input_tokens FROM usage_log")] == [("groq:a", 0)]


# --- state of the sphere -------------------------------------------------------

@pytest.mark.parametrize("voice, busy, tool, scene", [
    ("idle", False, "", "wait"), ("armed", False, "", "wait"), ("recording", False, "", "listen"),
    ("confirming", True, "telegram_send", "listen"), ("transcribing", False, "", "think"),
    ("thinking", False, "", "think"), ("idle", True, "", "think"), ("thinking", False, "weather", "do"),
    ("speaking", True, "", "speak"), ("error", False, "", "error"),
])
def test_scene_state(voice, busy, tool, scene) -> None:
    assert scene_state(voice, busy, tool) == scene
    assert state_text(scene, voice, tool)


def test_tool_events_switch_the_scene(window) -> None:
    bus = window.app.events
    window.api.on_event(bus.publish("tool_call", "weather", {"tool": "weather"}))
    assert window.pushed[0] == ("state", window.api.state()) and window.api.state()["scene"] == "do"
    assert window.api.state()["text"] == "Смотрю погоду"
    window.api.on_event(bus.signal("tool_done", {"tool": "weather"}))
    assert window.api.state()["scene"] == "wait"
    assert all(e.kind != "tool_done" for e in bus.history())  # live only


# --- bridge ----------------------------------------------------------------------

def test_only_declared_methods_can_be_called(window) -> None:
    for name in ("__init__", "call", "push", "app", "w", "_telegram", "nope", "methods"):
        with pytest.raises(ApiError):
            window.api.call(name, [], print, print)
    assert "permission" not in " ".join(window.api.methods)  # the page cannot approve actions


def test_every_method_the_page_calls_exists(window) -> None:
    code = "\n".join(p.read_text(encoding="utf-8") for p in (STATIC / "js").glob("*.js"))
    used = set(re.findall(r'J\.(?:call|run)\("([\w.]+)"', code))
    assert len(used) > 40
    assert used <= set(window.api.methods)


def test_page_data_is_json_and_has_no_keys(window) -> None:
    for name, args in (("home", ()), ("chat", ()), ("chat.list", ()), ("voice", ()), ("models", ()), ("tools", ()),
                       ("activity", ()), ("logs", ()), ("settings", ()), ("setup", ()), ("look", ()), ("stats", ("month",)),
                       *(("memory", (t,)) for t in ("facts", "contacts", "projects", "tasks", "checkpoints"))):
        text = json.dumps(call(window, name, *args), ensure_ascii=False)
        assert not re.search(r"(gsk_|nvapi-|sk-or-|sk_car_)[A-Za-z0-9]", text), name


def test_chat_round_trip_counts_usage(window, qapp) -> None:  # noqa: F811
    call(window, "chat.send", "Привет")
    assert window.api.state()["scene"] == "think"
    assert call(window, "chat")["messages"][-1]["text"] == "Привет"
    with pytest.raises(ApiError):
        window.api.call("chat.send", ["ещё"], print, print)
    wait_idle(window, qapp)
    data = call(window, "chat")
    assert [m["role"] for m in data["messages"]] == ["user", "assistant"] and not data["busy"]
    assert ("chat", {}) in window.pushed
    assert call(window, "stats", "day")["total"] == 1
    cid = data["id"]
    call(window, "chat.rename", cid, "Первый")
    assert call(window, "chat.list")[0]["title"] == "Первый"
    call(window, "chat.delete", cid)
    assert cid not in [c["id"] for c in call(window, "chat.list")]
    assert call(window, "stats", "day")["total"] == 1  # history of use survives


def test_tool_view_shows_files_and_errors() -> None:
    ok = tool_view("read_file", json.dumps({"status": "success", "data": {"path": "C:\\a\\b.txt"}}))
    assert ok["ok"] and ok["files"] == ["C:\\a\\b.txt"] and ok["label"] == "Читаю файл"
    assert not tool_view("bash_run", '{"status":"error","error":"код 1"}')["ok"]


@pytest.mark.parametrize("path", ["\\\\server\\share\\x.txt", "C:\\нет\\такого.txt", 'C:\\a" & calc.exe', "calc.exe"])
def test_file_show_refuses_anything_unusual(window, path) -> None:
    with pytest.raises(ApiError):
        window.api.call("file.show", [path], print, print)


def test_memory_crud(window) -> None:
    call(window, "memory.save", "facts", {"content": "Любит чай", "type": "preference", "temporary": True, "days": 3})
    row = call(window, "memory", "facts")["rows"][0]
    assert row["content"] == "Любит чай" and row["temporary"] and row["expires"]
    call(window, "memory.save", "facts", {**row, "content": "Любит кофе", "temporary": False})
    assert call(window, "memory", "facts", "кофе")["rows"][0]["temporary"] is False
    call(window, "memory.delete", "facts", row["id"])
    assert not call(window, "memory", "facts")["rows"]
    call(window, "memory.save", "projects", {"name": "Aurora", "tech": "Python, Qt"})
    project = call(window, "memory", "projects")["rows"][0]
    call(window, "memory.save", "note", {"project": project["id"], "content": "Собрать", "kind": "next_action"})
    note = call(window, "memory", "projects")["rows"][0]["notes"][0]
    call(window, "memory.save", "note", {"id": note["id"], "done": True})
    assert call(window, "memory", "projects")["rows"][0]["notes"][0]["done"]
    with pytest.raises(ApiError):
        window.api.call("memory.save", ["contacts", {"name": "Без ника"}], print, print)


def test_settings_save_validates(window) -> None:
    d = call(window, "settings")
    refs = [c["ref"] for c in d["chain"]]
    body = {"threshold": 5, "keep": 1000, "max_out": 1, "confirm": "никогда", "style": {**d["style"], "tone": "business"}}
    with pytest.raises(ApiError):
        window.api.call("settings.save", [{**body, "chain": ["evil:model"]}], print, print)
    call(window, "settings.save", {**body, "chain": refs[:1]})
    assert window.app.style.tone == "business"
    from assistant.config.providers import load_config

    cfg = load_config()
    assert cfg.compaction_threshold == 0.9 and cfg.keep_recent_messages == 40 and cfg.max_output_tokens == 256
    assert cfg.raw["permissions"]["confirm"] == "high"


# --- appearance -------------------------------------------------------------------

def test_look_ignores_garbage() -> None:
    look = Look().merged({"accent": "red;}", "font": "Comic", "pattern": 3, "motion": "yes",
                          "lights": {"think": "url(x)", "boom": "#ffffff"}})
    assert look == Look()
    look = look.merged({"accent": "#00FF00", "font": "onest", "style": "none", "base": "nowhere",
                        "lights": {"do": "#123456"}})
    assert look.style == "pixel" and look.base == "white"
    assert look.light("do") == "#123456" and look.light("wait") == "#00ff00"  # waiting follows the accent
    assert Look.from_config(look.to_config()) == look


def test_look_is_saved_and_reset(window) -> None:
    from assistant.config.providers import load_config

    page = call(window, "look.set", {"font": "dela", "accent": "#2f5bff", "lights": {"think": "#111111"}})
    assert page["font"] == "dela" and window.ui.accent == "#2f5bff"
    assert Look.from_config(load_config().raw["ui"]).light("think") == "#111111"
    page = call(window, "look.reset")
    assert page["accent"] == theme.ACCENT and page["font"] == theme.FONT_SET and page["lights"]["think"] == theme.LIGHTS["think"][1]


@pytest.mark.parametrize("key", theme.BASES)
def test_base_colors_are_readable(key) -> None:
    base = theme.BASES[key]
    assert theme.contrast(base.paper, base.ink) >= 7
    assert theme.contrast(base.paper, base.accent) >= 3
    from assistant.ui_qt.style import mix

    assert theme.contrast(base.paper, mix(base.paper, base.ink, 0.66)) >= 4.5  # muted text


def test_each_style_keeps_its_own_choice() -> None:
    look = Look().merged({"style": "classic"})
    assert look.dark and look.font == "jost" and look.accent == theme.BASES["night"].accent
    look = look.merged({"accent": "#112233", "font": "onest"})
    look = look.merged({"base": "sun"})
    assert look.accent == theme.BASES["sun"].accent and not look.dark  # a base brings its own accent
    assert look.merged({"accent": "#112233"}).merged({"base": "sun"}).accent == "#112233"  # same base again
    back = look.merged({"style": "pixel"})
    assert (back.base, back.font, back.accent) == ("white", "pixel", theme.ACCENT)
    again = Look.from_config(back.to_config()).merged({"style": "classic"})
    assert again.base == "sun" and again.font == "onest"
    assert again.reset().base == "night"


def test_settings_of_the_first_version_become_pixel() -> None:
    look = Look.from_config({"accent": "#2f5bff", "font": "dela", "lights": {"do": "#123456"}, "motion": False})
    assert (look.style, look.accent, look.font, look.light("do")) == ("pixel", "#2f5bff", "dela", "#123456")
    assert not look.motion and look.merged({"style": "classic"}).font == "jost"


def test_native_dialogs_follow_the_base(window, qapp) -> None:  # noqa: F811
    from tests.unit.test_qt_gui import wait_until

    call(window, "look.set", {"style": "classic", "base": "wine"})
    assert wait_until(qapp, lambda: theme.BASES["wine"].paper in qapp.styleSheet())
    call(window, "look.set", {"style": "pixel"})


def test_every_font_set_is_styled_and_bundled() -> None:
    css, fonts = ((STATIC / f).read_text(encoding="utf-8") for f in ("app.css", "fonts.css"))
    families = set(re.findall(r'font-family:"([^"]+)"', fonts))
    for key in theme.FONT_SETS:
        block = css[css.index(f"[data-font={key}]"):].split("}")[0]
        assert "--display" in block and set(re.findall(r'--(?:display|text): "([^"]+)"', block)) <= families, key
    for name in re.findall(r"url\((fonts/[^)]+)\)", fonts):
        assert (STATIC / name).is_file(), name


# --- static files --------------------------------------------------------------------

def test_page_loads_nothing_from_outside() -> None:
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    assert "connect-src 'none'" in (STATIC / "overlay.html").read_text(encoding="utf-8")
    assert "connect-src 'none'" in html and "script-src 'self'" in html and "unsafe-eval" not in html
    for ref in set(re.findall(r'(?:src|href)="([^"]+)"', html)) - {"lang.js"}:  # made by host.py
        assert (STATIC / ref).is_file(), ref
    ours = "\n".join(p.read_text(encoding="utf-8") for p in (STATIC / "js").glob("*.js"))
    assert "eval(" not in ours and "insertAdjacentHTML" not in ours
    assert ours.count("innerHTML") == 1  # icon constants only


def test_every_built_in_style_has_an_entrance() -> None:
    page = (STATIC / "index.html").read_text(encoding="utf-8")
    entrance = (STATIC / "js" / "entrance.js").read_text(encoding="utf-8")
    assert page.index("js/sphere.js") < page.index("js/entrance.js") < page.index("js/main.js")
    for style in ("pixel", "classic"):
        assert re.search(rf"^    {style}: \{{$", entrance, re.M), style


def test_figure_sets_only_what_the_shaders_know() -> None:
    sphere = (STATIC / "js" / "sphere.js").read_text(encoding="utf-8")
    shaders = sphere + (STATIC / "js" / "classic.js").read_text(encoding="utf-8")
    declared = {n.strip() for line in re.findall(r"uniform \w+ ([^;]+);", shaders) for n in line.split(",")}
    assert set(re.findall(r"\bu\.(u[A-Z]\w*)", sphere)) <= declared


def test_static_handler_stays_inside() -> None:
    pytest.importorskip("PySide6.QtWebEngineCore")
    from assistant.ui_web.host import static_file

    assert static_file("/index.html")[0] == b"text/html"
    assert static_file("/../api.py") is None and static_file("/../../config/providers.toml") is None
    assert static_file("/C:/Windows/win.ini") is None and static_file("/nope.js") is None


def test_page_and_figure_files_are_all_there() -> None:
    for name in ("index.html", "overlay.html"):
        html = (STATIC / name).read_text(encoding="utf-8")
        assert html.count("<!-- pack styles -->") == html.count("<!-- pack scripts -->") == 1
        assert html.index("lang.js") < html.index("i18n.js") < html.index("core.js")


# --- the figure over the desktop (Win+Alt) -----------------------------------------------

class FakeOverlay:
    """The logic of ListenOverlay without a browser page."""

    def __init__(self, monkeypatch, qapp):  # noqa: F811
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QWidget

        from assistant.ui_web import overlay

        class Page(QWidget):
            appear, follow, leave = (getattr(overlay.ListenOverlay, n) for n in ("appear", "follow", "leave"))
            _fit, preview = overlay.ListenOverlay._fit, overlay.ListenOverlay.preview

        self.sent = sent = []
        self.w = w = Page()
        w.api = type("Api", (), {"state": staticmethod(lambda: {"scene": "wait"})})
        w.bridge = type("Bridge", (), {"push": staticmethod(lambda kind, data: sent.append(kind))})
        w.editing = w._previewing = False
        w.scale = 1.0
        w._hover = QTimer(w)
        w._spoke, w._leave = False, QTimer(w, singleShot=True)
        w._leave.timeout.connect(w.leave)
        w._gone = QTimer(w, singleShot=True, interval=30)
        w._gone.timeout.connect(w.hide)


def test_overlay_comes_listens_and_goes(monkeypatch, qapp) -> None:  # noqa: F811
    pytest.importorskip("PySide6.QtWebEngineWidgets")
    from tests.unit.test_qt_gui import wait_until

    fake = FakeOverlay(monkeypatch, qapp)
    fake.w.appear()
    fake.w.follow("wait")  # the microphone is still starting: stay
    assert fake.w.isVisible() and fake.w._leave.remainingTime() > 5000
    fake.w.follow("listen")
    fake.w.follow("think")
    assert not fake.w._leave.isActive()
    fake.w.follow("wait")
    assert wait_until(qapp, lambda: "leave" in fake.sent, 3)
    fake.w.follow("listen")  # «Джарвис» again while leaving
    assert fake.sent == ["appear", "leave", "appear"] and fake.w.isVisible()
    fake.w.follow("wait")
    assert wait_until(qapp, lambda: not fake.w.isVisible(), 3)


def test_slider_shows_the_figure_in_its_new_size(monkeypatch, qapp) -> None:  # noqa: F811
    pytest.importorskip("PySide6.QtWebEngineWidgets")
    fake = FakeOverlay(monkeypatch, qapp)
    fake.w.preview(1.2)
    fake.w.preview(9)
    assert fake.w.scale == 2.0 and fake.sent == ["appear", "size", "size"]
    assert 0 < fake.w._leave.remainingTime() <= 1600  # goes away by itself
    fake.w.appear()  # Win+Alt meanwhile: now he listens
    fake.w.follow("listen")
    fake.w.preview(0.5)
    assert not fake.w._leave.isActive()
    fake.w.hide()


def test_size_of_the_figure_is_kept(window) -> None:
    call(window, "overlay.resize", 1.5)
    assert call(window, "overlay.scale") == 1.5 == call(window, "settings")["overlay_scale"]


def test_hotkey_shows_the_overlay_and_never_the_window(window, monkeypatch) -> None:
    seen = []
    monkeypatch.setattr(window.voice, "activate_listening", lambda source: seen.append(source))
    window.web = object()
    window.overlay = type("O", (), {"appear": lambda self: seen.append("overlay"), "hide": lambda self: None,
                                    "shutdown": lambda self: None, "deleteLater": lambda self: None})()
    window.on_hotkey("listen")
    assert seen == ["overlay", "hotkey"] and not window.isVisible()
    window.web = None


def test_colors_do_not_freeze_the_web_window(window, qapp) -> None:  # noqa: F811
    """Restyling hidden Qt widgets takes half a second: only what is shown gets the new sheet."""
    from tests.unit.test_qt_gui import wait_until

    window.ui.widgets_hidden = True
    before = qapp.styleSheet()
    call(window, "look.set", {"style": "classic", "base": "forest"})
    assert not wait_until(qapp, lambda: qapp.styleSheet() != before, 0.6)
    assert theme.BASES["forest"].paper in window.ui.sheet()


def test_confirmation_uses_the_current_colors(qapp, monkeypatch) -> None:  # noqa: F811
    from types import SimpleNamespace

    from PySide6.QtWidgets import QMessageBox

    from assistant.ui_qt.bridge import PermissionAsker

    seen = []
    monkeypatch.setattr(QMessageBox, "exec", lambda self: seen.append(self.styleSheet()))
    asker = PermissionAsker()
    asker.sheet = lambda: "QWidget { color: #123456; }"
    request = SimpleNamespace(tool_name="x", spoken="Удалить?", description="", risk="high", params={}, parameters={},
                              arguments={}, reason="", details="")
    assert asker(request) is False and "#123456" in seen[0]


def test_window_hides_after_the_page_is_ready(window, qapp) -> None:  # noqa: F811
    from types import SimpleNamespace

    from tests.unit.test_qt_gui import wait_until

    hidden = SimpleNamespace(isVisible=lambda: True, hide=lambda: None)
    window.tray = SimpleNamespace(icon=hidden, hint_shown=True, set_state=lambda *_: None)
    window.show()
    window.close()
    assert window.isVisible() and ("closing", {}) in window.pushed
    call(window, "window.away")
    assert wait_until(qapp, lambda: not window.isVisible(), 0.25)
    window.show()
    window.close()  # the page does not answer: the window closes anyway
    assert wait_until(qapp, lambda: not window.isVisible(), 1)
    window.show()
    window.close()
    window.bring_to_front()  # wanted again at once
    assert not wait_until(qapp, lambda: not window.isVisible(), 0.5)
    window.tray = None
