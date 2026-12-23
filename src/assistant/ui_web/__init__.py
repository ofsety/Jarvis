"""The web interface of the desktop app: a local page inside the Jarvis window.

Everything is served from ``static/`` through the private ``jarvis://`` scheme
(see host.py): no web server, no internet, no access to local files. The page
talks to the assistant only through the whitelisted methods of api.py.
"""
from __future__ import annotations

from pathlib import Path

STATIC = Path(__file__).resolve().parent / "static"


def web_available() -> bool:
    """True if QtWebEngine can be imported (package PySide6-WebEngine)."""
    try:
        from PySide6 import QtWebChannel, QtWebEngineCore, QtWebEngineWidgets  # noqa: F401
    except ImportError:
        return False
    return (STATIC / "index.html").is_file()


__all__ = ["STATIC", "web_available"]
