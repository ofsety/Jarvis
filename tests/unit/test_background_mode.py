"""Background mode: global chords, tray icon, single instance, fewer confirmations."""
from __future__ import annotations

import os
import subprocess
import sys
import time
import uuid

import pytest

from assistant.tools.base import Tool, ToolPermission, ToolResult
from assistant.tools.permissions import PermissionManager, policy_for
from assistant.ui_qt.hotkeys import ChordTracker

WIN, ALT, LALT, CTRL, SHIFT, D = 0x5B, 0x12, 0xA4, 0xA2, 0xA0, 0x44


def press(tracker: ChordTracker, *keys: int) -> list[tuple[str | None, bool]]:
    """Press keys in order, release them in reverse; returns every result."""
    out = [tracker.feed(k, True) for k in keys]
    out += [tracker.feed(k, False) for k in reversed(keys)]
    return out


def actions(results) -> list[str]:
    return [a for a, _ in results if a]


class TestChordTracker:
    def test_win_alt_listens(self) -> None:
        assert actions(press(ChordTracker(), WIN, LALT)) == ["listen"]

    def test_order_and_alt_variant_do_not_matter(self) -> None:
        assert actions(press(ChordTracker(), ALT, WIN)) == ["listen"]

    def test_win_alt_ctrl_opens_and_listens(self) -> None:
        assert actions(press(ChordTracker(), CTRL, WIN, LALT)) == ["open_listen"]

    def test_fires_once_when_everything_is_released(self) -> None:
        t = ChordTracker()
        t.feed(WIN, True), t.feed(LALT, True)
        assert t.feed(LALT, False)[0] is None  # Win still held
        assert t.feed(WIN, False)[0] == "listen"

    def test_mask_key_sent_once_on_the_first_release(self) -> None:
        results = press(ChordTracker(), WIN, LALT)
        masks = [m for _, m in results]
        assert masks == [False, False, True, False]

    def test_windows_shortcut_is_left_alone(self) -> None:
        t = ChordTracker()
        results = press(t, WIN, LALT, D)  # Win+Alt+D: Windows' own date/time flyout
        assert actions(results) == [] and not any(m for _, m in results)
        assert actions(press(t, WIN, LALT)) == ["listen"]  # state was reset

    def test_shift_makes_it_another_chord(self) -> None:
        results = press(ChordTracker(), WIN, LALT, SHIFT)
        assert actions(results) == [] and not any(m for _, m in results)

    def test_single_modifiers_do_nothing(self) -> None:
        t = ChordTracker()
        assert actions(press(t, WIN)) == [] and actions(press(t, LALT)) == []
        assert actions(press(t, CTRL, LALT)) == []

    def test_typing_without_modifiers_is_ignored(self) -> None:
        t = ChordTracker()
        assert actions(press(t, D)) == []
        assert actions(press(t, WIN, LALT)) == ["listen"]


# --- fewer confirmations -----------------------------------------------------------


def _tool(level: ToolPermission, phrase: str = "") -> Tool:
    class T(Tool):
        name = f"t_{level.name.lower()}"
        description = "Сделать что-то. Подробности."
        permission = level
        parameters = {"type": "object", "properties": {}, "required": []}

        def confirm_phrase(self, arguments):
            return phrase

        def execute(self, **kwargs) -> ToolResult:
            return ToolResult.success(data="ok", tool_name=self.name)

    return T()


class TestConfirmPolicy:
    @pytest.mark.parametrize(("confirm", "level", "asks"), [
        ("high", ToolPermission.LOW, False),
        ("high", ToolPermission.MEDIUM, False),  # the default: no question for ordinary steps
        ("high", ToolPermission.HIGH, True),
        ("medium", ToolPermission.MEDIUM, True),
        ("medium", ToolPermission.HIGH, True),
        ("", ToolPermission.MEDIUM, False),
        ("HIGH ", ToolPermission.HIGH, True),
    ])
    def test_levels(self, confirm, level, asks) -> None:
        allowed, request = PermissionManager(policy=policy_for(confirm)).check_permission(_tool(level))
        assert allowed is (not asks) and (request is not None) is asks

    def test_spoken_question_comes_from_the_tool(self) -> None:
        manager = PermissionManager(policy=policy_for("high"))
        _, request = manager.check_permission(_tool(ToolPermission.HIGH, "Удалить файл a.txt?"))
        assert request.spoken == "Удалить файл a.txt?"

    def test_spoken_fallback(self) -> None:
        _, request = PermissionManager().check_permission(_tool(ToolPermission.HIGH))
        assert request.spoken == "Нужно подтверждение: сделать что-то. Делаем?"

    def test_app_config_default_is_high(self, tmp_path, monkeypatch) -> None:
        from assistant.config.providers import load_config

        monkeypatch.setenv("JARVIS_CONFIG_FILE", str(tmp_path / "absent.toml"))
        assert load_config().raw["permissions"]["confirm"] == "high"


# --- tray icon and single instance (offscreen Qt) ----------------------------------------

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets")


@pytest.fixture(scope="module")
def qapp():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def test_icon_and_ico_file(qapp, tmp_path) -> None:
    from assistant.ui_qt.tray import STATE_COLORS, jarvis_icon, jarvis_pixmap, write_ico

    assert not jarvis_icon().isNull()
    assert jarvis_pixmap(32).width() == 32
    ico = write_ico(tmp_path / "jarvis.ico")
    data = ico.read_bytes()
    assert data[:4] == b"\x00\x00\x01\x00"  # ICONDIR, type 1 = icon
    count = int.from_bytes(data[4:6], "little")
    first = int.from_bytes(data[18:22], "little")  # offset of the first image
    assert count == 4 and data[first:first + 4] == b"\x89PNG"
    assert {"armed", "recording", "off"} <= set(STATE_COLORS)


def test_instance_name_is_per_user_and_stable() -> None:
    from assistant.ui_qt.tray import instance_name

    assert instance_name() == instance_name() and instance_name().startswith("jarvis-assistant-")


def test_second_launch_reaches_the_running_one(qapp, monkeypatch) -> None:
    from assistant.ui_qt import tray

    # A private pipe name, so a Jarvis running on this machine is not touched.
    name = f"jarvis-test-{uuid.uuid4().hex[:8]}"
    monkeypatch.setattr(tray, "instance_name", lambda: name)
    assert tray.signal_running_instance("show", timeout_ms=200) is False  # nobody running yet
    server = tray.InstanceServer()
    got: list[str] = []
    server.command.connect(got.append)
    # The second launch is another process (a thread without a Qt event loop
    # never flushes its pipe write on Windows).
    code = ("import os, sys; os.environ['QT_QPA_PLATFORM'] = 'offscreen';"
            "from PySide6.QtWidgets import QApplication; app = QApplication([]);"
            "from assistant.ui_qt import tray; tray.instance_name = lambda: sys.argv[1];"
            "sys.exit(0 if tray.signal_running_instance('open_listen') else 3)")
    client = subprocess.Popen([sys.executable, "-c", code, name])
    end = time.time() + 20
    while (not got or client.poll() is None) and time.time() < end:
        qapp.processEvents()
        time.sleep(0.01)
    assert client.wait(5) == 0 and got == ["open_listen"]
    server.server.close()


_LAUNCH = '''
import os, sys, time
os.environ["QT_QPA_PLATFORM"] = "offscreen"
from PySide6.QtWidgets import QApplication
app = QApplication([])
from assistant.ui_qt import tray
tray.instance_name = lambda: sys.argv[1]
lock = tray.claim_instance("show", wait_s=30)
if lock is None:
    print("second"); sys.exit()
print("first", flush=True)
if sys.argv[2] == "0":  # already leaving: the pipe is closed, the voice is not yet
    time.sleep(float(sys.argv[3])); lock.release(); sys.exit()
time.sleep(2.0)  # the window is being built, nobody answers yet
server = tray.InstanceServer()
got = []
server.command.connect(got.append)
end = time.time() + 30
while len(got) < int(sys.argv[2]) and time.time() < end:
    app.processEvents(); time.sleep(0.01)
server.close()
lock.release()
print("asked", len(got))
'''


def _launch(name: str, asks: int = 0, leaving_s: float = 0.0) -> subprocess.Popen:
    return subprocess.Popen([sys.executable, "-c", _LAUNCH, name, str(asks), str(leaving_s)],
                            stdout=subprocess.PIPE, text=True)


@pytest.mark.skipif(sys.platform != "win32", reason="named mutex")
def test_launches_at_the_same_time_leave_one_jarvis() -> None:
    name = f"jarvis-test-{uuid.uuid4().hex[:8]}"
    runs = [_launch(name, asks=2) for _ in range(3)]
    out = sorted(p.communicate(timeout=60)[0].split() for p in runs)
    assert out == [["first", "asked", "2"], ["second"], ["second"]]


@pytest.mark.skipif(sys.platform != "win32", reason="named mutex")
def test_launch_during_the_exit_waits_and_then_starts() -> None:
    name = f"jarvis-test-{uuid.uuid4().hex[:8]}"
    old = _launch(name, leaving_s=4.0)
    assert old.stdout is not None and old.stdout.readline().strip() == "first"
    new = _launch(name)
    assert new.stdout is not None and new.stdout.readline().strip() == "first"
    assert old.wait(1) == 0  # started only after the old one had gone
    new.communicate(timeout=30)


@pytest.mark.skipif(sys.platform != "win32", reason="named mutex")
def test_a_crashed_jarvis_does_not_block_the_next_and_a_silent_one_is_reported(monkeypatch) -> None:
    from assistant.ui_qt import tray

    name = f"jarvis-test-{uuid.uuid4().hex[:8]}"
    monkeypatch.setattr(tray, "instance_name", lambda: name)
    other = _launch(name, asks=99)
    assert other.stdout is not None and other.stdout.readline().strip() == "first"
    with pytest.raises(tray.InstanceStuck):
        tray.claim_instance(wait_s=0.3)
    other.kill()
    other.wait(5)
    lock = tray.claim_instance(wait_s=5)
    assert lock is not None
    lock.release()
