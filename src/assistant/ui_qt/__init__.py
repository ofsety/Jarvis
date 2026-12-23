"""PySide6 desktop GUI (the only user interface; no terminal UI)."""
from __future__ import annotations

import sys
import threading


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

    from assistant.ui_qt.tray import InstanceServer, jarvis_icon, signal_running_instance

    if signal_running_instance("background" if background else "show"):
        return 0

    from assistant.app import build_app
    from assistant.config.providers import load_config
    from assistant.ui_qt.tray import refresh_shortcuts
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
    if not background:
        window.show()
    try:
        return int(qt.exec())
    finally:
        app.close()


__all__ = ["run_app"]
