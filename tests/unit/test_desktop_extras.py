"""Reminders, weather, file search, power / «не беспокоить», screen vision (all offline)."""
from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

import pytest

from assistant.tools.base import ToolPermission
from assistant.tools.filefind import FileFindTool, _skipped, build_query
from assistant.tools.reminders import ReminderStore, ReminderTool, Scheduler, announcement, spoken_due
from assistant.tools.screen import ScreenTool, VisionClient
from assistant.tools.selection import select_groups
from assistant.tools.system import PowerTool, Quiet, QuietTool
from assistant.tools.weather import WeatherTool


class Clock:
    def __init__(self, at: datetime) -> None:
        self.at = at

    def __call__(self) -> datetime:
        return self.at


# --- reminders ---------------------------------------------------------------

def test_reminder_add_list_cancel_and_persist(tmp_path: Path) -> None:
    clock = Clock(datetime(2026, 12, 22, 10, 0, 0))
    store = ReminderStore(tmp_path / "r.json", now=clock)
    tool = ReminderTool(store)
    res = tool.execute(action="add", text="позвонить маме", in_minutes=10)
    assert res.is_success and res.data["when"] == "сегодня в 10:10"
    assert tool.execute(action="add", text="x", at="2026-12-23T09:00").data["when"] == "завтра в 09:00"
    assert [r["text"] for r in tool.execute(action="list").data["reminders"]] == ["позвонить маме", "x"]
    # a new store on the same file sees them (survives restarts)
    assert len(ReminderStore(tmp_path / "r.json", now=clock).list()) == 2
    assert tool.execute(action="cancel", ref="мам").data["cancelled"] == ["позвонить маме"]
    assert not tool.execute(action="cancel", ref="нет такого").is_success
    assert not tool.execute(action="add", text="y", at="2026-12-21T09:00").is_success  # past
    assert not tool.execute(action="add", text="y").is_success  # no time


def test_reminder_due_late_and_too_old(tmp_path: Path) -> None:
    clock = Clock(datetime(2026, 12, 22, 10, 0, 0))
    store = ReminderStore(tmp_path / "r.json", now=clock)
    store.add("скоро", clock.at + timedelta(minutes=1))
    store.add("давно", clock.at + timedelta(seconds=30))
    store.add("потом", clock.at + timedelta(hours=2))
    clock.at += timedelta(minutes=5)
    due = store.pop_due()
    assert [(r.text, late) for r, late in due] == [("давно", True), ("скоро", True)]
    assert [r.text for r in store.list()] == ["потом"]
    clock.at += timedelta(hours=20)  # more than LATE_LIMIT: dropped silently
    assert store.pop_due() == [] and store.list() == []


def test_scheduler_tick_notifies(tmp_path: Path) -> None:
    clock = Clock(datetime(2026, 12, 22, 10, 0, 0))
    store = ReminderStore(tmp_path / "r.json", now=clock)
    store.add("Таймер", clock.at + timedelta(seconds=5), kind="timer")
    fired = []
    sched = Scheduler(store, lambda r, late: fired.append(announcement(r, late)))
    assert sched.tick() == 0
    clock.at += timedelta(seconds=6)
    assert sched.tick() == 1
    assert fired == ["Таймер: время вышло."]


def test_announcement_and_spoken_due() -> None:
    store_now = datetime(2026, 12, 22, 10, 0)
    assert spoken_due(datetime(2026, 12, 25, 8, 5), store_now) == "25.12 в 08:05"
    from assistant.tools.reminders import Reminder

    r = Reminder("a", "выпить таблетку", "2026-12-22T09:00:00")
    assert announcement(r, False) == "Напоминаю: выпить таблетку."
    assert "с опозданием" in announcement(r, True)


def test_default_store_path_is_isolated_in_tests(tmp_path: Path) -> None:
    # conftest points JARVIS_REMINDERS_FILE at tmp: the user's real reminders are never touched
    assert ReminderStore().path == tmp_path / "reminders.json"


# --- weather -----------------------------------------------------------------

def fake_weather(url: str, params: dict) -> dict:
    if "geocoding" in url:
        return {"results": [{"name": "Севилья", "admin1": "Андалусия", "country": "Испания",
                             "latitude": 38.3, "longitude": -0.48}]} if params["name"] != "Нигде" else {}
    assert params["forecast_days"] == 2
    return {"current": {"time": "2026-12-22T10:00", "temperature_2m": 11.2, "apparent_temperature": 9.8,
                        "relative_humidity_2m": 70, "precipitation": 0, "weather_code": 2,
                        "wind_speed_10m": 3.1, "wind_gusts_10m": 6.0},
            "daily": {"time": ["2026-12-22", "2026-12-23"], "weather_code": [2, 61],
                      "temperature_2m_max": [15, 14], "temperature_2m_min": [8, 9],
                      "precipitation_sum": [0, 3.2], "precipitation_probability_max": [5, 80],
                      "wind_speed_10m_max": [5, 7], "sunrise": ["2026-12-22T08:10", "2026-12-23T08:10"],
                      "sunset": ["2026-12-22T17:40", "2026-12-23T17:41"]}}


def test_weather_formats_forecast() -> None:
    tool = WeatherTool(getter=fake_weather)
    res = tool.execute(city="Севилья", days=2)
    assert res.is_success
    assert res.data["place"] == "Севилья, Андалусия, Испания"
    assert res.data["now"]["temp"] == 11.2
    assert [d["sunrise"] for d in res.data["days"]] == ["08:10", "08:10"]
    assert res.data["days"][1]["precipitation_chance"] == 80


def test_weather_needs_city_and_reports_unknown() -> None:
    assert not WeatherTool(getter=fake_weather).execute().is_success
    assert "не найден" in WeatherTool(getter=fake_weather).execute(city="Нигде").error
    assert WeatherTool(default_city="Севилья", getter=fake_weather).execute(days=2).is_success


# --- file search ---------------------------------------------------------------

def test_build_query_escapes_and_filters() -> None:
    q = build_query(["договор", "o'neil"], "document", "pdf", datetime(2026, 12, 1), None,
                    r"C:\Users\me", 10)
    assert "SCOPE='file:C:/Users/me'" in q
    assert "System.FileName LIKE '%договор%'" in q
    assert "o''neil" in q  # quotes doubled
    assert "System.Kind = 'document'" in q and "System.FileExtension = '.pdf'" in q
    assert "System.DateModified >= '2026-12-01 00:00:00'" in q
    assert q.startswith("SELECT TOP 30 ")


def test_skipped_paths() -> None:
    assert _skipped(r"C:\Users\me\project\.venv\lib\x.py")
    assert _skipped(r"C:\Users\me\.cache\a.txt")
    assert not _skipped(r"C:\Users\me\Documents\отчёт.pdf")


def test_file_find_uses_index_then_falls_back(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import assistant.tools.filefind as ff

    monkeypatch.setattr(ff, "SKIP_PARTS", tuple(p for p in ff.SKIP_PARTS if p != "\\appdata\\"))  # tmp is there
    rows = [{"path": r"C:\Users\me\Documents\отчёт.pdf", "modified": "2026-12-20 10:00", "size": 1},
            {"path": r"C:\Users\me\.venv\x.pdf", "modified": "2026-12-20 10:00", "size": 1}]
    tool = FileFindTool(index=lambda q: rows, home=tmp_path)
    res = tool.execute(words=["отчёт"])
    assert res.data["source"] == "index" and [r["path"] for r in res.data["files"]] == [rows[0]["path"]]

    (tmp_path / "Documents").mkdir()
    (tmp_path / "Documents" / "Отчёт за год.pdf").write_text("x")
    (tmp_path / "Documents" / "фото.jpg").write_text("x")

    def broken(q: str) -> list:
        raise OSError("no index")

    res = FileFindTool(index=broken, home=tmp_path).execute(words=["отчет"], kind="document")
    assert res.data["source"] == "folders"
    assert [Path(r["path"]).name for r in res.data["files"]] == ["Отчёт за год.pdf"]
    assert not FileFindTool(index=broken, home=tmp_path).execute().is_success  # nothing to search for


# --- power / do not disturb -------------------------------------------------------

def test_power_risk_levels_and_commands() -> None:
    calls = []
    tool = PowerTool(run={"lock": lambda: calls.append("lock"), "screen_off": lambda: calls.append("off"),
                          "suspend": lambda h: calls.append(("suspend", h)),
                          "shutdown": lambda args: calls.append(("shutdown", args))})
    assert tool.permission_for({"action": "lock"}) == ToolPermission.LOW
    assert tool.permission_for({"action": "sleep"}) == ToolPermission.MEDIUM
    assert tool.permission_for({"action": "shutdown"}) == ToolPermission.HIGH
    assert tool.permission_for({"action": "???"}) == ToolPermission.HIGH
    assert "Несохранённое" in tool.confirm_phrase({"action": "restart", "delay_s": 30})
    tool.execute(action="lock")
    res = tool.execute(action="shutdown", delay_s=30)
    assert res.data["in_seconds"] == 30
    tool.execute(action="cancel")
    assert calls == ["lock", ("shutdown", ["/s", "/t", "30"]), ("shutdown", ["/a"])]
    assert not tool.execute(action="dance").is_success


def test_quiet_tool() -> None:
    quiet = Quiet()
    tool = QuietTool(quiet)
    assert tool.execute(on=True).data == {"do_not_disturb": True} and quiet.on
    tool.execute(on=False)
    assert not quiet.on


# --- screen -----------------------------------------------------------------------

class FakeKey:
    def reveal(self) -> str:
        return "k"


class FakePool:
    def __init__(self, has_keys: bool = True) -> None:
        self.has_keys = has_keys

    def scoped(self, _name, own_limits=False):
        return self

    def call(self, fn):
        return fn(FakeKey())


class FakeProviders:
    def __init__(self, pools: dict) -> None:
        self.pools = pools

    def pool(self, name: str):
        return self.pools[name]


def test_vision_chain_falls_through_to_next_model() -> None:
    seen = []

    def post(url, payload, timeout, headers):
        seen.append(payload["model"])
        if "groq" in url:
            raise RuntimeError("503")
        assert payload["messages"][0]["content"][1]["image_url"]["url"].startswith("data:image/jpeg;base64,")
        return {"choices": [{"message": {"content": " Открыт VS Code. "}}]}

    vision = VisionClient(FakeProviders({"groq": FakePool(), "nvidia": FakePool()}),
                          chain=("groq:m1", "nvidia:m2"), post=post)
    tool = ScreenTool(vision=vision, grabber=lambda: b"jpeg")
    res = tool.execute(question="что открыто?", area="screen")
    assert res.is_success and res.data == {"answer": "Открыт VS Code.", "model": "nvidia:m2"}
    assert seen == ["m1", "m2"]
    assert tool.permission == ToolPermission.MEDIUM and "облачной модели" in tool.risk_note({})


def test_vision_without_keys_fails_cleanly() -> None:
    vision = VisionClient(FakeProviders({"groq": FakePool(has_keys=False)}), chain=("groq:m1", "openrouter:x"))
    res = ScreenTool(vision=vision, grabber=lambda: b"jpeg").execute(area="screen")
    assert not res.is_success and "недоступны" in res.error


def test_screen_grab_failure() -> None:
    def grab() -> bytes:
        raise OSError("no display")

    assert "снимок" in ScreenTool(grabber=grab).execute(area="screen").error


# --- tool selection ---------------------------------------------------------------

@pytest.mark.parametrize("text,group", [
    ("заблокируй компьютер", "system"), ("выключи компьютер через минуту", "system"),
    ("включи режим не беспокоить", "system"), ("что у меня на экране?", "screen"),
])
def test_selection_groups(text: str, group: str) -> None:
    assert group in select_groups(text)


def test_registered_in_app_registry(tmp_path: Path) -> None:
    from assistant.app import register_tools
    from assistant.core.events import EventBus
    from assistant.memory.database import Database
    from assistant.agent.session import Session
    from assistant.tools.registry import ToolRegistry

    db = Database(tmp_path / "t.db")
    session = Session.open(db, EventBus(db), system_prompt="S")
    reg = ToolRegistry()
    register_tools(reg, session, system_tools=False)
    names = {t.name for t in reg.list_tools()}
    assert {"reminder", "weather", "file_find"} <= names  # safe: on even without desktop tools
    assert "system_power" not in names
    reg = ToolRegistry()
    register_tools(reg, session)
    names = {t.name for t in reg.list_tools()}
    assert {"system_power", "do_not_disturb", "screen_look"} <= names
    db.close()
