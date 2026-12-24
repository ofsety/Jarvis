"""PySide6 desktop GUI (the only user interface; no terminal UI)."""
from __future__ import annotations

import sys
import threading
from typing import Any


def run_app(*, lang: str = "", prefer: str = "", system_tools: bool = True, background: bool = False) -> int:
    """Build the assistant and run the Qt event loop.

    Only one Jarvis runs per user: a second launch asks the running one to
    show its window and exits. ``background`` starts with the tray icon
    only (Win+Alt to talk, Win+Alt+Ctrl to open the window).
    """
    from PySide6.QtWidgets import QApplication

    from assistant.ui_web import web_available

    web = web_available()
    if web:  # both must happen before the QApplication exists
        from assistant.ui_web.host import register_scheme

        register_scheme()

    from assistant.ui_qt.tray import set_app_user_model_id

    set_app_user_model_id()  # before any window: the taskbar shows the Jarvis icon, not Python's
    qt = QApplication.instance() or QApplication(sys.argv)
    qt.setApplicationName("Jarvis")

    from assistant.ui_qt.tray import InstanceStuck, claim_instance

    try:
        lock = claim_instance("background" if background else "show")
    except InstanceStuck:
        _say_stuck(lang)
        return 1
    if lock is None:
        return 0
    try:
        return _run(qt, lang=lang, prefer=prefer, system_tools=system_tools, background=background, web=web)
    finally:
        lock.release()  # only now: until here the microphone and the voice may still be ours


def _say_stuck(lang: str) -> None:
    from PySide6.QtWidgets import QMessageBox

    from assistant.config.providers import load_config
    from assistant.i18n import set_language, tr

    set_language(lang or str(load_config().raw.get("app", {}).get("lang", "ru")))
    QMessageBox.warning(None, "Jarvis", tr(
        "Jarvis уже запущен, но не отвечает. Завершите процесс pythonw.exe в диспетчере задач "
        "и запустите Jarvis снова."))


def _run(qt: Any, *, lang: str, prefer: str, system_tools: bool, background: bool, web: bool) -> int:
    from assistant.app import build_app
    from assistant.config.providers import load_config
    from assistant.ui_qt.tray import InstanceServer, jarvis_icon, refresh_shortcuts
    from assistant.ui_qt.window import MainWindow
    from assistant.voice.speech_text import morph

    qt.setWindowIcon(jarvis_icon())
    refresh_shortcuts()
    qt.setQuitOnLastWindowClosed(False)  # closing the window keeps Jarvis in the tray
    config = load_config()
    language = lang or str(config.raw.get("app", {}).get("lang", "ru"))
    app = build_app(lang=language, prefer=prefer, system_tools=system_tools, config=config)
    # The Russian dictionaries take about a second to load: not during the first answer.
    threading.Thread(target=morph, daemon=True, name="morph").start()
    window = MainWindow(app, tray=True, web=web)  # applies the theme (accent from [ui] accent)
    server = InstanceServer()
    server.command.connect(window.on_instance_command)
    window.leaving.connect(server.close)
    if not background:
        window.show()
    try:
        return int(qt.exec())
    finally:
        app.close()


__all__ = ["run_app"]
