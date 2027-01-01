"""Main window: sidebar navigation + one page per section.

«Главная» (dashboard) and «Чат» are separate pages of one QStackedWidget:
switching only changes the visible page, so the conversation, a running
request and the voice loop are never reset. Theme and accent are applied to
the whole application and shared by all pages (see ui_qt/state.py).

With ``web=True`` the window shows the web interface (ui_web) and these pages
stay as hidden controllers: the same chat, voice loop and settings code works
behind both. Without QtWebEngine the pages themselves are the interface.
"""
from __future__ import annotations

import logging
import sys
import threading
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QApplication, QHBoxLayout, QLabel, QListWidget, QMainWindow, QStackedWidget, QWidget

from assistant.i18n import page_language, tr
from assistant.ui_qt.bridge import EventBridge, PermissionAsker
from assistant.ui_qt.pages.activity import ActivityPage
from assistant.ui_qt.pages.chat import ChatPage
from assistant.ui_qt.pages.home import HomePage
from assistant.ui_qt.pages.logs import LogsPage
from assistant.ui_qt.pages.memory import MemoryPage
from assistant.ui_qt.pages.providers import ProvidersPage
from assistant.ui_qt.pages.settings import SettingsPage
from assistant.ui_qt.pages.tools import ToolsPage
from assistant.ui_qt.pages.voice import VoicePage
from assistant.ui_qt.state import UiState

if TYPE_CHECKING:  # pragma: no cover
    from assistant.app import App
    from assistant.core.events import Event

logger = logging.getLogger(__name__)

SECTIONS = ("Главная", "Чат", "Голос", "AI-провайдеры", "Инструменты", "Память", "Активность", "Настройки", "Логи")
#: Section name -> page of the web interface.
ROUTES = {"Главная": "home", "Чат": "chat", "Голос": "voice", "AI-провайдеры": "models", "Инструменты": "tools",
          "Память": "memory", "Активность": "activity", "Настройки": "settings", "Логи": "logs"}


def _warm_screen_reader() -> None:
    """«Помоги мне с этим» must not wait for libraries the first time."""
    if sys.platform == "win32":
        from assistant.tools.desktop_view import warm_up

        threading.Thread(target=warm_up, daemon=True, name="warm-screen").start()


class MainWindow(QMainWindow):
    #: Global hotkey action from the hook thread -> GUI thread.
    hotkey = Signal(str)
    #: A reminder fired on the scheduler thread -> GUI thread.
    reminder = Signal(str)
    #: Emitted first thing on exit: from now on a new launch is not ours to answer.
    leaving = Signal()

    def __init__(self, app: App, tray: bool = False, web: bool = False) -> None:
        super().__init__()
        self.app = app
        self.web: Any = None
        self.api: Any = None
        self.overlay: Any = None
        self.marker: Any = None  # the frame around a button, made when first needed
        self._greet = True  # opening the window may play the opening of the style
        self._quitting = False
        self._hiding = QTimer(self, singleShot=True)
        self._hiding.timeout.connect(self.hide)
        self.tray: Any = None
        self.hotkeys: Any = None
        self.setWindowTitle("Jarvis")
        self.resize(1280, 820)

        self.asker = PermissionAsker(self)
        app.agent.permission_manager.set_confirmation_callback(self.confirm)

        self.ui = UiState(app)
        self.ui.apply_style()
        self.voice = VoicePage(app)
        self.chat = ChatPage(app, self.ui)
        self.home = HomePage(app, self.ui)
        self.providers = ProvidersPage(app)
        self.tools = ToolsPage(app)
        self.memory = MemoryPage(app)
        self.activity = ActivityPage(app)
        self.settings = SettingsPage(app)
        self.logs = LogsPage(app)
        pages = [self.home, self.chat, self.voice, self.providers, self.tools, self.memory, self.activity,
                 self.settings, self.logs]

        self.stack = QStackedWidget()
        for page in pages:
            self.stack.addWidget(page)
        self.nav = QListWidget()
        self.nav.setObjectName("Sidebar")
        self.nav.setFixedWidth(200)
        self.nav.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.nav.addItems([tr(name) for name in SECTIONS])
        self.nav.currentRowChanged.connect(self.stack.setCurrentIndex)
        self.nav.setCurrentRow(0)

        central = QWidget()
        row = QHBoxLayout(central)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        row.addWidget(self.nav)
        content = QWidget()
        cl = QHBoxLayout(content)
        cl.setContentsMargins(14, 10, 14, 10)
        cl.addWidget(self.stack)
        row.addWidget(content, 1)
        self.setCentralWidget(central)

        # Cross-page wiring.
        self.chat.changed.connect(self.memory.refresh)
        self.chat.changed.connect(self._update_status)
        self.memory.open_in_chat.connect(self.open_conversation)
        self.memory.resume_task.connect(self.resume_task)
        self.voice.answered.connect(self._after_voice)
        self.voice.listening_state.connect(self._voice_state)
        self.chat.listen_requested.connect(lambda: self.voice.activate_listening("button"))
        self.home.listen.connect(lambda: self.voice.activate_listening("button"))
        self.home.navigate.connect(self.section)
        self.home.ask.connect(self.ask_in_chat)
        self.home.new_chat.connect(self._new_chat)
        self.home.toggle_wake.connect(self._home_toggle_wake)
        self.home.set_wake(bool(self.voice.wake_on))

        self.bridge = EventBridge(app.events)
        self.bridge.event.connect(self._on_event)

        self.model_label = QLabel()
        self.task_label = QLabel()
        self.statusBar().addWidget(self.model_label)
        self.statusBar().addPermanentWidget(self.task_label)
        self._update_status()
        self.timer = QTimer(self)
        self.timer.setInterval(2000)
        self.timer.timeout.connect(self._update_status)
        self.timer.timeout.connect(self.watch_keys)
        self.timer.start()

        self.hotkey.connect(self.on_hotkey)
        self.reminder.connect(self._show_reminder)
        try:
            self.app.start_reminders(show=self.reminder.emit)
            QTimer.singleShot(9000, _warm_screen_reader)
        except Exception:
            logger.warning("reminders unavailable", exc_info=True)
        if web:
            self._setup_web()
        if tray:
            self._setup_tray()

    # --- web interface ----------------------------------------------------------

    def _setup_web(self) -> None:
        from assistant.ui_web.api import WebApi
        from assistant.ui_web.host import WebView

        self.api = WebApi(self)
        self.web = WebView(self.api, self)
        self.ui.widgets_hidden = True
        self.asker.sheet = self.ui.sheet
        self.native = self.takeCentralWidget()  # hidden, but its pages keep working
        self.native.hide()
        self.setCentralWidget(self.web)
        self.statusBar().hide()
        self.setMinimumSize(760, 560)

        api = self.api
        self.ui.activity.connect(lambda _st: api.push_state())
        self.ui.model_changed.connect(lambda _ref: api.push("model", api._model_choice()))
        self.ui.look_changed.connect(self._look_changed)
        self._tint_title_bar()
        self.chat.updated.connect(api.request_finished)
        self.voice.answered.connect(api.request_finished)
        self.voice.updated.connect(lambda: api.push("voice", {}))
        self.voice._hf_level.connect(self._push_level)
        self.voice._hf_exchange.connect(lambda role, text: api.push("heard", {"role": role, "text": text}))
        self.voice.draft.connect(lambda news: api.push("draft", news))
        self._level_at = 0.0

    def _push_level(self, value: int) -> None:
        import time

        now = time.monotonic()
        if now - self._level_at >= 0.06:
            self._level_at = now
            self.api.push("level", min(1.0, value / 3000))

    def _look_changed(self, look: Any) -> None:
        self.web.page().setBackgroundColor(QColor(look.paper))
        self._tint_title_bar()
        if self.tray is not None:
            self.tray.menu.setStyleSheet(self.ui.sheet())
        self.api.push("look", self.api.look())

    def language_changed(self) -> None:
        """Everything on the screen in the new language: the pages load again, the tray changes in place."""
        if self.tray is not None:
            self.tray.retranslate()
        self.voice.language_changed()
        if self.api is not None:
            self.api.push("lang", {"lang": self.app.lang, "page": page_language()})
        else:
            self.notice(tr("Интерфейс сменит язык после перезапуска Jarvis."), 8000)

    def _tint_title_bar(self) -> None:
        """A dark title bar over a dark page (Windows 10 20H1 and newer)."""
        try:
            import ctypes

            value = ctypes.c_int(int(self.ui.look.dark))
            ctypes.windll.dwmapi.DwmSetWindowAttribute(int(self.winId()), 20, ctypes.byref(value), 4)
        except Exception:
            logger.debug("title bar color unavailable", exc_info=True)

    # --- the figure over the desktop (Win+Alt) ------------------------------------

    def _make_overlay(self) -> None:
        if self.overlay is None and self.web is not None and not self._quitting:
            from assistant.ui_web.overlay import ListenOverlay

            self.overlay = ListenOverlay(self.api, self.web.shared_profile)

    def showEvent(self, event: Any) -> None:  # noqa: N802
        super().showEvent(event)
        if self.api is not None and not event.spontaneous():
            self.api.push("opened", {"greet": self._greet})
        self._greet = True

    def notice(self, text: str, ms: int = 6000) -> None:
        """A short message to the user in whichever interface is shown."""
        self.statusBar().showMessage(text, ms)
        if self.api is not None:
            self.api.push("toast", {"text": text})

    # --- background mode: tray + global hotkeys ---------------------------------

    def _setup_tray(self) -> None:
        from assistant.ui_qt.tray import Tray

        self.tray = Tray(on_open=self.bring_to_front, on_listen=lambda: self.on_hotkey("listen"),
                         on_toggle_wake=self._tray_toggle_wake, on_quit=self.quit)
        self.tray.show()
        self.voice.listening_state.connect(self.tray.set_state)
        self.voice.listening_state.connect(
            lambda st: self.tray.wake_action.setChecked(bool(self.voice.wake_on)))
        if bool(self.app.config.voice.get("hotkeys", True)):
            from assistant.ui_qt.hotkeys import GlobalHotkeys

            self.hotkeys = GlobalHotkeys(self.hotkey.emit)
            if self.web is not None:  # ready before the first press, but not at the cost of the start
                QTimer.singleShot(2500, self._make_overlay)
            if self.hotkeys.start():
                logger.info("global hotkeys on: Win+Alt = listen, Win+Alt+Ctrl = open + listen")
            else:
                logger.warning("global hotkeys unavailable: %s", self.hotkeys.error)
                self.notice(tr("Горячие клавиши недоступны: {0}", self.hotkeys.error), 8000)

    def _show_reminder(self, text: str) -> None:
        if self.tray is not None:
            self.tray.notify(text)
        self.notice(text, 15000)

    def _tray_toggle_wake(self) -> None:
        self.voice.toggle_hands_free()
        self.tray.wake_action.setChecked(bool(self.voice.wake_on))

    def on_hotkey(self, action: str) -> None:
        if action == "open_listen":
            self._greet = False  # he is asked to listen now, not to show the opening
            self.bring_to_front()
            self.section("Чат")
        elif self.web is not None:
            self._make_overlay()
            self.overlay.appear()
        self.voice.activate_listening("hotkey")

    def on_instance_command(self, command: str) -> None:
        """Another launch of Jarvis asked us to show up (we stay the only instance)."""
        if command != "background":
            self.bring_to_front()

    def page_is_away(self) -> None:
        if self._hiding.isActive():
            self._hiding.start(40)  # let the last frame reach the screen

    def bring_to_front(self) -> None:
        if self._hiding.isActive():  # closed and wanted again at once
            self._hiding.stop()
            self.api.push("opened", {"greet": False})
        if self.isMinimized():
            self.setWindowState(self.windowState() & ~Qt.WindowState.WindowMinimized)
        self.show()  # not showNormal(): a maximized window must stay as it is
        self.raise_()
        self.activateWindow()
        try:  # Windows refuses focus to background processes; borrow the foreground thread's input
            import ctypes

            user32 = ctypes.windll.user32
            hwnd = int(self.winId())
            fg = user32.GetForegroundWindow()
            if fg and fg != hwnd:
                fg_thread = user32.GetWindowThreadProcessId(fg, None)
                me = ctypes.windll.kernel32.GetCurrentThreadId()
                user32.AttachThreadInput(fg_thread, me, True)
                user32.SetForegroundWindow(hwnd)
                user32.AttachThreadInput(fg_thread, me, False)
        except Exception:
            pass

    def quit(self) -> None:
        self._quitting = True
        self.leaving.emit()
        self.close()
        QApplication.quit()

    def confirm(self, request: Any) -> bool:
        """Voice turn -> ask aloud («да»/«нет»); otherwise the dialog."""
        hf = getattr(self.voice, "hf", None)
        if hf is not None and hf.in_turn():
            answer = hf.confirm(request.spoken or tr("Подтвердите действие. Выполнить?"))
            self.app.events.publish(
                "permission", tr("Голосовое подтверждение {0}: {1}",
                                 request.tool_name, tr("да") if answer else tr("нет") if answer is False else tr("нет ответа — не выполнено")),
                {"tool": request.tool_name, "voice": True, "answer": answer})
            return bool(answer)
        return self.asker(request)

    def section(self, name: str) -> None:
        self.nav.setCurrentRow(SECTIONS.index(name))
        if self.api is not None:
            self.api.push("route", ROUTES[name])

    def ask_in_chat(self, prompt: str) -> None:
        """A quick action from Home: the question goes to the Chat page, which opens."""
        self.section("Чат")
        if self.chat.busy:
            self.notice(tr("Jarvis ещё отвечает. Подождите или нажмите «Стоп»."), 5000)
            return
        self.chat.send(prompt)

    def _new_chat(self) -> None:
        self.chat.new_conversation()
        self.section("Чат")
        self.chat.input.setFocus()

    def _home_toggle_wake(self) -> None:
        self.voice.toggle_hands_free()
        self.home.set_wake(bool(self.voice.wake_on))

    def _voice_state(self, state: str) -> None:
        self.ui.set_activity(state)
        self.home.set_wake(bool(self.voice.wake_on))

    def open_conversation(self, cid: str) -> None:
        self.chat.open_conversation(cid)
        self.section("Чат")

    def resume_task(self, task_id: str) -> None:
        self.section("Чат")
        self.chat.resume_task(task_id)

    def _after_voice(self) -> None:
        self.chat.render()
        self.chat.refresh_list()

    def _on_event(self, ev: Event) -> None:
        if ev.kind == "screen_point":
            self._point_at(ev.data.get("rect") or ())
            return
        self.activity.on_event(ev)
        if self.api is not None:
            self.api.on_event(ev)
        if ev.kind in ("provider_switch", "api_error", "key_status"):
            self.notice(ev.message)
            self._update_status()

    def _point_at(self, rect: Any) -> None:
        """Frame the button Jarvis talks about (tools/screen.py)."""
        if self.marker is None:
            from assistant.ui_qt.marker import Marker

            self.marker = Marker()
        self.marker.point(rect, self.ui.accent)

    def watch_keys(self) -> None:
        """The keys file is used as soon as it is saved, no restart is needed."""
        if self.app.keys_changed():
            self._update_status()
            if self.api is not None:
                self.api.push("keys", {})
                self.api.push("model", self.api._model_choice())

    def _update_status(self) -> None:
        s = self.app.session
        ready = sum(1 for e in self.app.providers.chain if e.status == "ready")
        self.model_label.setText(tr("Модель: {0} · готово моделей в цепочке: {1}",
                                    s.last_provider or '—', ready))
        task = s.current_task()
        self.task_label.setText(tr("Задача: {0} [{1}]", task.title[:50], task.status) if task else "")

    def closeEvent(self, event: Any) -> None:  # noqa: N802
        if self.tray is not None and not self._quitting and self.tray.icon.isVisible():
            # The close button only hides: hotkeys and the wake word keep working.
            event.ignore()
            if self.api is not None:
                # The last drawn picture is the first thing seen next time: let the page prepare it.
                self.api.push("closing", {})
                self._hiding.start(300)  # at the latest; usually page_is_away() comes sooner
            else:
                self.hide()
            if not self.tray.hint_shown:
                self.tray.hint_shown = True
                self.tray.notify(tr("Jarvis работает в фоне. Win+Alt — говорить, Win+Alt+Ctrl — открыть. "
                                    "Выход — через значок в трее."))
            return
        if self.hotkeys is not None:
            self.hotkeys.stop()
        if self.tray is not None:
            self.tray.icon.hide()
        self.timer.stop()
        self.bridge.close()
        if self.marker is not None:
            self.marker.close()
        if self.overlay is not None:
            self.overlay.hide()
            self.overlay.shutdown()
            self.overlay.deleteLater()
            self.overlay = None
        if self.web is not None:
            self.web.shutdown()
        self.app.agent.permission_manager.set_confirmation_callback(None)
        self.voice.shutdown()
        try:
            if self.app._voice is not None:
                self.app._voice.stop_speaking()
        except Exception:
            pass
        super().closeEvent(event)
