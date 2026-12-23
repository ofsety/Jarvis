"""QWebEngineView that shows the interface, and the bridge behind it.

Security: the page is ours, but it renders text written by language models
and other people (messages, web results). So it runs with a strict CSP from a
private scheme that serves only ``static/`` (and the files of installed
style packs, see packs.py); it cannot navigate, open windows,
read local files or reach the network, and it can call only the methods
api.py declares. Confirmations of risky actions are never shown here: they
stay a native dialog (or voice), so the page cannot approve anything itself.
"""
from __future__ import annotations

import json
import logging
import mimetypes
from typing import Any

from PySide6.QtCore import QBuffer, QFile, QIODevice, QObject, Qt, QUrl, Signal, Slot
from PySide6.QtGui import QColor, QDesktopServices
from PySide6.QtWebChannel import QWebChannel
from PySide6.QtWebEngineCore import (
    QWebEnginePage,
    QWebEngineProfile,
    QWebEngineScript,
    QWebEngineSettings,
    QWebEngineUrlScheme,
    QWebEngineUrlSchemeHandler,
)
from PySide6.QtWebEngineWidgets import QWebEngineView

from assistant.config.logging import redact
from assistant.i18n import catalog, page_language
from assistant.ui_web import STATIC, packs
from assistant.ui_web.api import ApiError, WebApi

logger = logging.getLogger(__name__)

SCHEME = b"jarvis"
ORIGIN = "jarvis://app/"


def register_scheme() -> None:
    """Must run before the QApplication is created (once per process)."""
    if QWebEngineUrlScheme.schemeByName(SCHEME).name() == SCHEME:
        return
    scheme = QWebEngineUrlScheme(SCHEME)
    scheme.setSyntax(QWebEngineUrlScheme.Syntax.Host)
    scheme.setFlags(QWebEngineUrlScheme.Flag.SecureScheme | QWebEngineUrlScheme.Flag.CorsEnabled)
    QWebEngineUrlScheme.registerScheme(scheme)


def static_file(path: str) -> tuple[bytes, bytes] | None:
    """(mime type, content) of a file inside ``static/`` or of a style pack; None for anything else."""
    root, name = STATIC.resolve(), path.lstrip("/")
    if name == "lang.js":
        return b"text/javascript", lang_script().encode()
    if name.startswith("styles/"):
        target = packs.pack_file(name.removeprefix("styles/"))
    else:
        target = (root / name).resolve()
        target = target if target.is_relative_to(root) else None
    if target is None or not target.is_file():
        return None
    kinds = {".js": "text/javascript", ".woff2": "font/woff2", ".html": "text/html", ".css": "text/css",
             ".svg": "image/svg+xml", ".webm": "video/webm", ".mp4": "video/mp4", ".jpg": "image/jpeg",
             ".webp": "image/webp"}
    mime = kinds.get(target.suffix) or mimetypes.guess_type(target.name)[0] or "application/octet-stream"
    data = target.read_bytes()
    if target.suffix == ".html":
        data = _with_packs(data)
    return mime.encode(), data


def lang_script() -> str:
    lang = page_language()
    text = json.dumps({"lang": lang, "strings": catalog(lang, "page")}, ensure_ascii=False)
    return f"window.JARVIS_LANG = {text};\n"


def _with_packs(html: bytes) -> bytes:
    """Styles and scripts of the packs, in the places marked in the page."""
    css = [f'<link rel="stylesheet" href="{f}">' for p in packs.PACKS.values() for f in p.with_suffix(".css")]
    js = [f'<script src="{f}"></script>' for p in packs.PACKS.values() for f in p.with_suffix(".js")]
    return (html.replace(b"<!-- pack styles -->", "\n".join(css).encode())
            .replace(b"<!-- pack scripts -->", "\n".join(js).encode())
            .replace(b'<html lang="ru"', f'<html lang="{page_language()}"'.encode())
            # An address of its own for each language: the browser keeps scripts in memory.
            .replace(b'src="lang.js"', f'src="lang.js?{page_language()}"'.encode()))


class _StaticHandler(QWebEngineUrlSchemeHandler):
    def requestStarted(self, job: Any) -> None:  # noqa: N802
        url = job.requestUrl()
        found = static_file(url.path()) if url.host() == "app" else None
        if found is None:
            job.fail(job.Error.UrlNotFound)
            return
        mime, data = found
        buffer = QBuffer(job)
        buffer.setData(data)
        buffer.open(QIODevice.OpenModeFlag.ReadOnly)
        job.reply(mime, buffer)


class _Page(QWebEnginePage):
    def acceptNavigationRequest(self, url: QUrl, kind: Any, is_main: bool) -> bool:  # noqa: N802
        if url.scheme() == "jarvis":
            return True
        if is_main and url.scheme() in ("http", "https"):
            QDesktopServices.openUrl(url)  # links in answers open in the normal browser
        return False

    def createWindow(self, _kind: Any) -> Any:  # noqa: N802
        return None

    def javaScriptConsoleMessage(self, level: Any, message: str, line: int, source: str) -> None:  # noqa: N802
        logger.log(logging.WARNING if "Error" in str(level) else logging.DEBUG,
                   "page: %s (%s:%s)", redact(message), source.rsplit("/", 1)[-1], line)


class Bridge(QObject):
    """The only object the page sees: ``invoke`` in, ``reply`` and ``event`` out."""

    reply = Signal(str)
    event = Signal(str)
    ready = Signal()

    def __init__(self, api: WebApi) -> None:
        super().__init__()
        self._api = api

    @Slot(int, str, str)
    def invoke(self, call_id: int, method: str, args_json: str) -> None:
        def done(value: Any) -> None:
            self._send(call_id, {"ok": True, "value": value})

        def failed(error: str) -> None:
            self._send(call_id, {"ok": False, "error": redact(error)})

        try:
            args = json.loads(args_json or "[]")
            self._api.call(method, args if isinstance(args, list) else [], done, failed)
        except ApiError as exc:
            failed(str(exc))
        except Exception as exc:
            logger.warning("page call %s failed", method, exc_info=True)
            failed(f"{type(exc).__name__}: {exc}")

    @Slot()
    def loaded(self) -> None:
        self.ready.emit()

    def _send(self, call_id: int, payload: dict[str, Any]) -> None:
        self.reply.emit(json.dumps({"id": call_id, **payload}, ensure_ascii=False, default=str))

    def push(self, kind: str, data: Any) -> None:
        self.event.emit(json.dumps({"kind": kind, "data": data}, ensure_ascii=False, default=str))


class WebView(QWebEngineView):
    def __init__(self, api: WebApi, parent: Any = None, name: str = "index.html", profile: Any = None,
                 clear: bool = False) -> None:
        """``profile``: shared with another view; ``clear``: the desktop shows through the page."""
        super().__init__(parent)
        self.api = api
        self._url = QUrl(ORIGIN + name)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
        self.setAcceptDrops(False)
        if profile is None:
            profile = QWebEngineProfile(self)  # off the record: nothing is written to disk
            self._handler = _StaticHandler(self)
            profile.installUrlSchemeHandler(SCHEME, self._handler)
        self.shared_profile = profile
        page = _Page(profile, self)
        page.setBackgroundColor(QColor(0, 0, 0, 0) if clear else QColor(api.w.ui.look.paper))
        s = page.settings()
        attr = QWebEngineSettings.WebAttribute
        for name, on in ((attr.LocalContentCanAccessFileUrls, False), (attr.LocalContentCanAccessRemoteUrls, False),
                         (attr.JavascriptCanOpenWindows, False), (attr.PluginsEnabled, False),
                         (attr.WebGLEnabled, True), (attr.Accelerated2dCanvasEnabled, True),
                         (attr.ScrollAnimatorEnabled, True), (attr.ShowScrollBars, True)):
            s.setAttribute(name, on)
        source = QFile(":/qtwebchannel/qwebchannel.js")
        source.open(QIODevice.OpenModeFlag.ReadOnly)
        script = QWebEngineScript()
        script.setName("qwebchannel")
        script.setSourceCode(bytes(source.readAll().data()).decode("utf-8"))
        script.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentCreation)
        script.setWorldId(QWebEngineScript.ScriptWorldId.MainWorld)
        page.scripts().insert(script)
        self.bridge = Bridge(api)
        channel = QWebChannel(page)
        channel.registerObject("jarvis", self.bridge)
        page.setWebChannel(channel)
        self._channel = channel
        self.setPage(page)
        self._send = self._push
        api.pages.append(self._send)
        page.renderProcessTerminated.connect(self._crashed)
        self.load(self._url)

    def wants(self, kind: str) -> bool:
        """Is an event worth sending to this page now?"""
        return kind != "level" or self.isVisible()

    def _push(self, kind: str, data: Any) -> None:
        if self.wants(kind):
            self.bridge.push(kind, data)

    def _crashed(self, status: Any, code: int) -> None:
        logger.warning("page process ended (%s, %s): reloading", status, code)
        if "Normal" not in str(status):
            self.load(self._url)

    def shutdown(self) -> None:
        """The page must go before its profile."""
        if self._send in self.api.pages:
            self.api.pages.remove(self._send)
        page = self.page()
        self.setPage(None)
        page.deleteLater()
