"""Tray icon, the Jarvis icon, single-instance guard and Windows shortcuts.

* The window's close button hides Jarvis to the tray; it keeps running for
  the hotkeys and the wake word. "Выход" in the tray menu quits.
* A second launch (shortcut clicked again) does not start a second Jarvis:
  it asks the running one to show its window and exits. This holds from the
  first moment of a start to the last moment of an exit (:func:`claim_instance`).
* :func:`create_shortcuts` puts "Jarvis" on the Desktop and in the Start
  menu (``pythonw`` without a console window).
"""
from __future__ import annotations

import ctypes
import getpass
import hashlib
import logging
import os
import struct
import sys
import time
from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QObject, Qt, Signal
from PySide6.QtGui import QAction, QColor, QIcon, QPainter, QPixmap
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QMenu, QSystemTrayIcon

from assistant.i18n import tr

logger = logging.getLogger(__name__)

STATE_COLORS = {
    "idle": "#ff3d8b", "off": "#ff3d8b", "armed": "#ff3d8b", "hotkey_only": "#ff3d8b",
    "recording": "#ff2d2d", "continuation": "#ff2d2d", "confirming": "#ff2d2d",
    "transcribing": "#7a3cff", "thinking": "#7a3cff", "speaking": "#00b86b", "error": "#8a8a8a",
}
STATE_TIPS = {
    "armed": "жду «Джарвис»", "hotkey_only": "Win+Alt — говорить", "recording": "слушаю…",
    "continuation": "слушаю продолжение…", "confirming": "жду «да» / «нет»", "transcribing": "распознаю…",
    "thinking": "думаю…", "speaking": "говорю…", "error": "ошибка голоса",
}


#: The light inside the mark when nothing special happens.
MARK_LIGHT = "#ff3d8b"


def jarvis_pixmap(size: int = 64, color: str = MARK_LIGHT) -> QPixmap:
    """The Jarvis mark: a black sphere of horizontal lines on white, a tilted rim, colored light inside.

    One drawing for the desktop and Start shortcuts, the window, the taskbar and
    the tray; only the tray changes the light (state of the assistant).
    """
    import math

    from PySide6.QtCore import QPointF, QRectF
    from PySide6.QtGui import QPainterPath, QPen

    scale = 4 if size < 64 else 1  # small sizes: draw larger and reduce, for even lines
    s = size * scale
    pm = QPixmap(s, s)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    ink, paper = QColor("#000000"), QColor("#ffffff")
    c = QPointF(s / 2, s / 2)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(paper)
    p.drawEllipse(c, s * 0.495, s * 0.495)

    disc = QPainterPath()
    disc.addEllipse(c, s * 0.495, s * 0.495)
    p.setClipPath(disc)
    with_rim = size >= 32
    radius = s * (0.35 if with_rim else 0.43)
    rows = 11 if size >= 48 else 6 if size >= 32 else 5
    pitch = 2 * radius / rows
    ball = QPainterPath()
    ball.addEllipse(c, radius, radius)
    p.fillPath(ball, ink)
    # gaps between the lines: wide in the middle, thin toward the edge
    gaps = QPainterPath()
    for i in range(rows):
        y = c.y() - radius + (i + 0.5) * pitch
        k = abs(i - (rows - 1) / 2) / (rows / 2)
        half = radius * math.sqrt(max(0.0, 1 - k * k))
        gap = pitch * (0.54 - 0.26 * k)
        left, right = half * 0.9, half * (0.8 - 0.25 * k)
        gaps.addRoundedRect(QRectF(c.x() - left, y - gap / 2, left + right, gap), gap / 2, gap / 2)
    p.fillPath(gaps, paper)
    core = QPainterPath()
    core.addEllipse(c, radius * 0.6, radius * 0.6)
    p.fillPath(gaps.intersected(core), QColor(color))

    if with_rim:  # behind the sphere at the top, in front of it at the bottom
        rx, ry, w = s * 0.445, s * 0.14, s * (0.045 if size >= 48 else 0.06)
        ring = QRectF(-rx, -ry, 2 * rx, 2 * ry)
        p.setBrush(Qt.BrushStyle.NoBrush)
        for front in (False, True):
            p.save()
            if not front:
                outside = QPainterPath()
                outside.addRect(QRectF(0, 0, s, s))
                p.setClipPath(outside.subtracted(ball))
            p.translate(c)
            p.rotate(-24)
            if front:
                p.setPen(QPen(paper, w * 2.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.FlatCap))
                p.drawArc(ring, 186 * 16, 168 * 16)
            p.setPen(QPen(ink, w, Qt.PenStyle.SolidLine, Qt.PenCapStyle.FlatCap))
            p.drawArc(ring, (178 if front else -2) * 16, 184 * 16)
            p.restore()
    p.end()
    if scale > 1:
        pm = pm.scaled(size, size, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
    return pm


def jarvis_icon(color: str = MARK_LIGHT) -> QIcon:
    icon = QIcon()
    for size in (16, 24, 32, 48, 64, 256):
        icon.addPixmap(jarvis_pixmap(size, color))
    return icon


#: Taskbar identity: without it Windows groups the window under pythonw.exe and shows the Python icon.
APP_USER_MODEL_ID = "Jarvis.Assistant"


def set_app_user_model_id(app_id: str = APP_USER_MODEL_ID) -> bool:
    """Give this process its own taskbar identity (call before the first window is created)."""
    if sys.platform != "win32":
        return False
    try:
        import ctypes

        return ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(app_id) == 0
    except Exception:
        return False


def write_ico(path: Path) -> Path:
    """A .ico file (PNG-compressed images) for the Windows shortcuts."""
    images = []
    for size in (16, 32, 48, 256):
        data = QByteArray()
        buf = QBuffer(data)
        buf.open(QIODevice.OpenModeFlag.WriteOnly)
        jarvis_pixmap(size).save(buf, "PNG")
        images.append((size, bytes(data.data())))
    header = struct.pack("<HHH", 0, 1, len(images))
    offset = 6 + 16 * len(images)
    entries, blobs = b"", b""
    for size, png in images:
        dim = 0 if size >= 256 else size
        entries += struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(png), offset + len(blobs))
        blobs += png
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(header + entries + blobs)
    return path


# --- single instance ---------------------------------------------------------

def instance_name() -> str:
    user = hashlib.sha1(getpass.getuser().encode("utf-8")).hexdigest()[:10]
    return f"jarvis-assistant-{user}"


def signal_running_instance(command: str = "show", timeout_ms: int = 800) -> bool:
    """True if another Jarvis is running (it received ``command``)."""
    sock = QLocalSocket()
    sock.connectToServer(instance_name())
    if not sock.waitForConnected(timeout_ms):
        return False
    sock.write(command.encode("utf-8") + b"\n")
    sock.flush()
    sock.waitForBytesWritten(timeout_ms)
    # The running instance closes the connection once it has read the line;
    # disconnecting first could drop the command.
    if sock.state() == QLocalSocket.LocalSocketState.ConnectedState:
        sock.waitForDisconnected(timeout_ms)
    if sock.state() != QLocalSocket.LocalSocketState.UnconnectedState:
        sock.disconnectFromServer()  # graceful: sends what is still buffered
        sock.waitForDisconnected(timeout_ms)
    return True


class InstanceLock:
    """A named mutex: at most one process of this user holds it.

    Windows frees it when the process ends, also after a crash. The pipe of
    :class:`InstanceServer` cannot do this job: it appears only when the window
    is ready, and Windows lets two servers listen under one name.
    """

    def __init__(self) -> None:
        self._handle = 0

    def acquire(self) -> bool:
        if sys.platform != "win32" or self._handle:
            return True
        k32 = _kernel32()
        handle = k32.CreateMutexW(None, False, f"Local\\{instance_name()}")
        if not handle:
            logger.warning("single-instance mutex failed: error %s", ctypes.get_last_error())
            return True  # never lock the user out of Jarvis because of this
        if k32.WaitForSingleObject(handle, 0) in (0x0, 0x80):  # free, or its owner died
            self._handle = handle
            return True
        k32.CloseHandle(handle)
        return False

    def release(self) -> None:
        """On the thread that acquired it."""
        if self._handle:
            _kernel32().ReleaseMutex(self._handle)
            _kernel32().CloseHandle(self._handle)
            self._handle = 0


def _kernel32() -> Any:
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateMutexW.restype = ctypes.c_void_p
    k32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
    k32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    k32.WaitForSingleObject.restype = ctypes.c_uint32
    k32.ReleaseMutex.argtypes = k32.CloseHandle.argtypes = [ctypes.c_void_p]
    return k32


class InstanceStuck(RuntimeError):
    """Another Jarvis holds the lock but does not answer."""


def claim_instance(command: str = "show", wait_s: float = 120.0) -> InstanceLock | None:
    """The lock if we are the only Jarvis; None if a running one took ``command``.

    When the other one is still starting or already closing it does not answer
    yet (or any more), so we wait for its answer or for the lock.
    """
    lock = InstanceLock()
    end = time.monotonic() + wait_s
    while True:
        mine = lock.acquire()
        if signal_running_instance(command):
            lock.release()
            return None
        if mine:
            return lock
        if time.monotonic() >= end:
            raise InstanceStuck
        time.sleep(0.2)


class InstanceServer(QObject):
    command = Signal(str)

    def __init__(self) -> None:
        super().__init__()
        self.server = QLocalServer(self)
        QLocalServer.removeServer(instance_name())  # stale socket after a crash
        if not self.server.listen(instance_name()):
            logger.warning("single-instance server failed: %s", self.server.errorString())
        self._readers: set[_CommandReader] = set()
        self.server.newConnection.connect(self._accept)

    def close(self) -> None:
        """Jarvis is closing: a new launch must start its own, not wake this one."""
        self.server.close()

    def _accept(self) -> None:
        while self.server.hasPendingConnections():
            reader = _CommandReader(self.server.nextPendingConnection(), self._done)
            self._readers.add(reader)
            reader.poll()

    def _done(self, reader: "_CommandReader", command: str) -> None:
        self._readers.discard(reader)
        self.command.emit(command)


class _CommandReader(QObject):
    """Reads one command line from a second launch, without blocking the GUI."""

    def __init__(self, sock: QLocalSocket, on_done: Callable[["_CommandReader", str], None]) -> None:
        super().__init__()
        self.sock = sock
        self.on_done = on_done
        self.buf = b""
        self.finished = False
        sock.readyRead.connect(self._on_ready_read)
        sock.disconnected.connect(self._on_disconnected)

    def _on_ready_read(self) -> None:
        self.poll()

    def _on_disconnected(self) -> None:
        self.poll(closed=True)

    def poll(self, closed: bool = False) -> None:
        if self.finished:
            return
        if self.sock.bytesAvailable() > 0:  # an early readAll() on Windows stalls the pipe reader
            self.buf += bytes(self.sock.readAll().data())
        if b"\n" not in self.buf and not closed \
                and self.sock.state() == QLocalSocket.LocalSocketState.ConnectedState:
            return  # the line is not complete yet
        self.finished = True
        line = self.buf.split(b"\n", 1)[0].decode("utf-8", errors="replace").strip()
        self.sock.disconnectFromServer()
        self.sock.deleteLater()
        self.on_done(self, line or "show")


# --- tray --------------------------------------------------------------------

class Tray(QObject):
    def __init__(self, on_open: Callable[[], None], on_listen: Callable[[], None],
                 on_toggle_wake: Callable[[], None], on_quit: Callable[[], None]) -> None:
        super().__init__()
        self.icon = QSystemTrayIcon(jarvis_icon())
        menu = QMenu()
        open_action = QAction(menu)
        open_action.triggered.connect(on_open)
        listen_action = QAction(menu)
        listen_action.triggered.connect(on_listen)
        self.wake_action = QAction(menu)
        self.wake_action.setCheckable(True)
        self.wake_action.triggered.connect(on_toggle_wake)
        quit_action = QAction(menu)
        quit_action.triggered.connect(on_quit)
        for a in (open_action, listen_action, self.wake_action):
            menu.addAction(a)
        menu.addSeparator()
        menu.addAction(quit_action)
        self.menu = menu
        self.icon.setContextMenu(menu)
        self.icon.activated.connect(lambda reason: on_open()
                                    if reason == QSystemTrayIcon.ActivationReason.Trigger else None)
        self._state = ""
        self.hint_shown = False
        self._actions = (open_action, listen_action, self.wake_action, quit_action)
        self.retranslate()

    def retranslate(self) -> None:
        """Texts in the current language (again after it changes)."""
        for action, text in zip(self._actions, ("Открыть Jarvis", "Говорить (Win+Alt)",
                                                "Голосовая активация «Джарвис»", "Выход"), strict=True):
            action.setText(tr(text))
        self._tip()

    def _tip(self) -> None:
        tip = tr(STATE_TIPS.get(self._state, ""))
        self.icon.setToolTip("Jarvis" + (f" — {tip}" if tip else tr(" — Win+Alt: говорить, Win+Alt+Ctrl: открыть")))

    def show(self) -> None:
        if QSystemTrayIcon.isSystemTrayAvailable():
            self.icon.show()

    def set_state(self, state: str) -> None:
        if state == self._state:
            return
        self._state = state
        self.icon.setIcon(jarvis_icon(STATE_COLORS.get(state, MARK_LIGHT)))
        self._tip()

    def notify(self, text: str) -> None:
        if self.icon.isVisible():
            self.icon.showMessage("Jarvis", text, jarvis_icon(), 4000)


# --- shortcuts -----------------------------------------------------------------

def project_root() -> Path:
    return Path(__file__).resolve().parents[3]


def _write_shortcut(shell, lnk: Path, background: bool) -> Path:  # pragma: no cover - Windows shell
    root = project_root()
    exe = Path(sys.executable)
    pythonw = exe.with_name("pythonw.exe") if exe.with_name("pythonw.exe").is_file() else exe
    icon = write_ico(Path.home() / ".config" / "jarvis" / "jarvis.ico")
    lnk.parent.mkdir(parents=True, exist_ok=True)
    sc = shell.CreateShortcut(str(lnk))
    sc.TargetPath = str(pythonw)
    sc.Arguments = f'"{root / "run.py"}"' + (" --background" if background else "")
    sc.WorkingDirectory = str(root)
    sc.IconLocation = str(icon)
    sc.Description = tr("Jarvis — голосовой ассистент (Win+Alt — говорить)")
    sc.Save()
    _stamp_app_id(lnk)
    return lnk


def _stamp_app_id(lnk: Path) -> None:  # pragma: no cover - Windows shell
    """Same AppUserModelID on the shortcut: a pinned Jarvis and the running window share one button."""
    try:
        import pythoncom  # type: ignore
        from win32com.propsys import propsys, pscon  # type: ignore

        store = propsys.SHGetPropertyStoreFromParsingName(str(lnk), None, 2, propsys.IID_IPropertyStore)  # GPS_READWRITE
        store.SetValue(pscon.PKEY_AppUserModel_ID, propsys.PROPVARIANTType(APP_USER_MODEL_ID, pythoncom.VT_LPWSTR))
        store.Commit()
    except Exception:
        logger.debug("could not set the AppUserModelID on %s", lnk, exc_info=True)


def refresh_shortcuts() -> None:  # pragma: no cover - Windows shell
    """Rewrite the icon file and update existing Jarvis shortcuts (new icon, taskbar identity)."""
    try:
        icon = write_ico(Path.home() / ".config" / "jarvis" / "jarvis.ico")
        import win32com.client  # type: ignore

        shell = win32com.client.Dispatch("WScript.Shell")
        for folder in ("Desktop", "Programs"):
            lnk = Path(shell.SpecialFolders(folder)) / "Jarvis.lnk"
            if lnk.is_file():
                _stamp_app_id(lnk)
        if startup_shortcut().is_file():
            _stamp_app_id(startup_shortcut())
        refresh_shell_icons(icon)
    except Exception:
        logger.debug("shortcut refresh failed", exc_info=True)


def refresh_shell_icons(icon: Path) -> None:  # pragma: no cover - Windows shell
    """Explorer caches icons by path: tell it that this file (and the shortcuts) changed."""
    try:
        import ctypes

        shell32 = ctypes.windll.shell32
        update_item, assoc_changed, path_w, idlist = 0x2000, 0x08000000, 0x0005, 0x0000
        shell32.SHChangeNotify(update_item, path_w, ctypes.c_wchar_p(str(icon)), None)
        shell32.SHChangeNotify(assoc_changed, idlist, None, None)
    except Exception:
        logger.debug("shell icon refresh failed", exc_info=True)


def create_shortcuts(desktop: bool = True, start_menu: bool = True,
                     background: bool = False) -> list[Path]:  # pragma: no cover - Windows shell
    """Jarvis.lnk on the Desktop and in the Start menu; returns the created paths."""
    import win32com.client  # type: ignore

    shell = win32com.client.Dispatch("WScript.Shell")
    targets = []
    if desktop:
        targets.append(Path(shell.SpecialFolders("Desktop")) / "Jarvis.lnk")
    if start_menu:
        targets.append(Path(shell.SpecialFolders("Programs")) / "Jarvis.lnk")
    return [_write_shortcut(shell, lnk, background) for lnk in targets]


def startup_shortcut() -> Path:
    """Jarvis.lnk in the user's Startup folder (no admin rights needed)."""
    appdata = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    return Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / "Jarvis.lnk"


def autostart_enabled() -> bool:
    return startup_shortcut().is_file()


def set_autostart(enabled: bool) -> Path:  # pragma: no cover - Windows shell
    """Start Jarvis with Windows, in the tray (``--background``), or stop doing so."""
    lnk = startup_shortcut()
    if not enabled:
        lnk.unlink(missing_ok=True)
        return lnk
    import win32com.client  # type: ignore

    return _write_shortcut(win32com.client.Dispatch("WScript.Shell"), lnk, background=True)
