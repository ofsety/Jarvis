"""Global modifier-only hotkeys: Win+Alt and Win+Alt+Ctrl.

Windows' RegisterHotKey needs a non-modifier key, so a chord made only of
modifiers is detected with a low-level keyboard hook (WH_KEYBOARD_LL) on
its own thread. The hook only observes: every key is passed on unchanged.
The chord fires when all its keys are released, and only if no other key
was pressed meanwhile (Win+Alt+D, Win+Alt+R and friends keep working).

On release Windows would open the Start menu (Win) or a window's menu bar
(Alt). To prevent that, one neutral "mask" key (VK 0xE8, unassigned) is
sent, the same trick AutoHotkey uses. Nothing is typed into any window.

The hook callback must return fast, so actions are handed to a callback
that should only post to the GUI thread (a Qt signal).
"""
from __future__ import annotations

import logging
import sys
import threading
from typing import Callable

logger = logging.getLogger(__name__)

VK_NAMES = {
    0x5B: "win", 0x5C: "win",
    0x12: "alt", 0xA4: "alt", 0xA5: "alt",
    0x11: "ctrl", 0xA2: "ctrl", 0xA3: "ctrl",
    0x10: "shift", 0xA0: "shift", 0xA1: "shift",
}
DEFAULT_CHORDS: dict[frozenset[str], str] = {
    frozenset({"win", "alt"}): "listen",
    frozenset({"win", "alt", "ctrl"}): "open_listen",
}
MASK_VK = 0xE8


class ChordTracker:
    """Pure chord logic (unit-tested): feed key events, get actions."""

    def __init__(self, chords: dict[frozenset[str], str] | None = None) -> None:
        self.chords = chords or DEFAULT_CHORDS
        self.held: set[str] = set()
        self.peak: set[str] = set()
        self.spoiled = False
        self.masked = False

    def feed(self, vk: int, down: bool) -> tuple[str | None, bool]:
        """Returns (action fired or None, send the mask key now)."""
        name = VK_NAMES.get(vk)
        if down:
            if name is None:
                if self.held:
                    self.spoiled = True  # e.g. Win+Alt+D: a Windows shortcut, not ours
                return None, False
            self.held.add(name)
            self.peak.add(name)
            return None, False
        if name is None:
            return None, False
        mask = False
        if not self.spoiled and not self.masked and {"win", "alt"} <= self.peak \
                and frozenset(self.peak) in self.chords:
            mask = self.masked = True
        self.held.discard(name)
        action = None
        if not self.held:
            if not self.spoiled:
                action = self.chords.get(frozenset(self.peak))
            self.peak = set()
            self.spoiled = False
            self.masked = False
        return action, mask


class GlobalHotkeys:
    """Runs the keyboard hook on a daemon thread; ``on_action(name)`` per chord."""

    def __init__(self, on_action: Callable[[str], None],
                 chords: dict[frozenset[str], str] | None = None) -> None:
        self.on_action = on_action
        self.tracker = ChordTracker(chords)
        self._thread: threading.Thread | None = None
        self._thread_id = 0
        self._started = threading.Event()
        self.error = ""

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> bool:
        if sys.platform != "win32":
            self.error = "global hotkeys need Windows"
            return False
        if self.running:
            return True
        self._thread = threading.Thread(target=self._run, name="global-hotkeys", daemon=True)
        self._thread.start()
        self._started.wait(3.0)
        return self.running and not self.error

    def stop(self) -> None:
        if self._thread_id:
            import ctypes

            ctypes.windll.user32.PostThreadMessageW(self._thread_id, 0x0012, 0, 0)  # WM_QUIT
        if self._thread is not None:
            self._thread.join(2.0)
        self._thread = None
        self._thread_id = 0

    def _run(self) -> None:  # pragma: no cover - needs a real keyboard hook
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        LRESULT = ctypes.c_ssize_t
        HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)

        class KBDLLHOOKSTRUCT(ctypes.Structure):
            _fields_ = [("vkCode", wintypes.DWORD), ("scanCode", wintypes.DWORD), ("flags", wintypes.DWORD),
                        ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]

        user32.SetWindowsHookExW.argtypes = (ctypes.c_int, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD)
        user32.SetWindowsHookExW.restype = wintypes.HHOOK
        user32.CallNextHookEx.argtypes = (wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
        user32.CallNextHookEx.restype = LRESULT
        user32.UnhookWindowsHookEx.argtypes = (wintypes.HHOOK,)
        user32.keybd_event.argtypes = (wintypes.BYTE, wintypes.BYTE, wintypes.DWORD, ctypes.c_size_t)
        kernel32.GetModuleHandleW.restype = wintypes.HMODULE

        def proc(n_code: int, w_param: int, l_param: int) -> int:
            if n_code == 0:
                info = ctypes.cast(l_param, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                if not info.flags & 0x10:  # LLKHF_INJECTED: ignore synthetic keys (our mask too)
                    down = w_param in (0x0100, 0x0104)  # WM_KEYDOWN, WM_SYSKEYDOWN
                    try:
                        action, mask = self.tracker.feed(int(info.vkCode), down)
                        if mask:
                            user32.keybd_event(MASK_VK, 0, 0, 0)
                            user32.keybd_event(MASK_VK, 0, 2, 0)  # KEYEVENTF_KEYUP
                        if action:
                            self.on_action(action)
                    except Exception:
                        logger.debug("hotkey handler failed", exc_info=True)
            return user32.CallNextHookEx(None, n_code, w_param, l_param)

        callback = HOOKPROC(proc)  # keep a reference for the hook's lifetime
        self._thread_id = kernel32.GetCurrentThreadId()
        hook = user32.SetWindowsHookExW(13, callback, kernel32.GetModuleHandleW(None), 0)  # WH_KEYBOARD_LL
        if not hook:
            self.error = f"SetWindowsHookEx failed ({ctypes.get_last_error()})"
            logger.warning("Global hotkeys unavailable: %s", self.error)
            self._started.set()
            return
        self._started.set()
        msg = wintypes.MSG()
        try:
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            user32.UnhookWindowsHookEx(hook)
            del callback
