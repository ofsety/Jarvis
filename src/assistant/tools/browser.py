"""Chrome Browser Controller.

* ``browser_open`` opens a URL or a web search in the user's normal Chrome
  (or the default browser when Chrome is not installed).
* ``browser_tabs`` controls a separate *Jarvis* Chrome window through the
  DevTools Protocol: list, open, activate, navigate, close tabs and read a
  tab's text. It uses its own profile (``~/.config/jarvis/chrome-profile``)
  because Chrome does not allow remote debugging of the main profile, and
  so the assistant never sees the user's own tabs, cookies or passwords.
  The debugging port listens on 127.0.0.1 only.

Logins, CAPTCHAs and payments are left to the user: the tools never type
into pages or click buttons.
"""
from __future__ import annotations

import logging
import time
import urllib.parse
import webbrowser
from pathlib import Path
from typing import Any

from assistant.i18n import tr
from assistant.tools import _proc
from assistant.tools.base import Tool, ToolPermission, ToolResult
from assistant.tools.cdp import CDPClient, CDPError

logger = logging.getLogger(__name__)

CHROME_CANDIDATES = (
    r"%ProgramFiles%\Google\Chrome\Application\chrome.exe",
    r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe",
    r"%LocalAppData%\Google\Chrome\Application\chrome.exe",
)
DEFAULT_PORT = 9222
SEARCH_URL = "https://www.google.com/search?q="
PAGE_TEXT_LIMIT = 8000


def find_chrome() -> str | None:
    return _proc.find_program("chrome", CHROME_CANDIDATES)


def profile_dir() -> Path:
    return Path.home() / ".config" / "jarvis" / "chrome-profile"


def normalize_url(url: str) -> str:
    """http(s) only; bare domains get https://. Raises ValueError otherwise."""
    url = url.strip().strip("<>\"'")
    if not url:
        raise ValueError(tr("Пустой адрес"))
    parsed = urllib.parse.urlparse(url)
    if not parsed.scheme:
        url = "https://" + url
        parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError(tr("Разрешены только адреса http/https, получено: {0}", parsed.scheme or url))
    return url


def search_url(query: str) -> str:
    return SEARCH_URL + urllib.parse.quote_plus(query.strip())


class JarvisChrome:
    """The DevTools-controlled Chrome instance (started on demand)."""

    def __init__(self, port: int = DEFAULT_PORT, chrome: str | None = None, client: CDPClient | None = None,
                 spawner: Any = None) -> None:
        self.port = port
        self._chrome = chrome
        self.client = client or CDPClient(port)
        self._spawn = spawner or _proc.spawn

    def ensure(self, first_url: str = "about:blank", wait_s: float = 10.0) -> bool:
        """True if it was already running; starts it otherwise."""
        if self.client.available():
            return True
        exe = self._chrome or find_chrome()
        if not exe:
            raise CDPError(tr("Google Chrome не найден"))
        prof = profile_dir()
        prof.mkdir(parents=True, exist_ok=True)
        self._spawn([exe, f"--remote-debugging-port={self.port}", "--remote-debugging-address=127.0.0.1",
                     f"--user-data-dir={prof}", "--no-first-run", "--no-default-browser-check",
                     # pages behind a game or another window keep working (Spotify, web chats)
                     "--disable-backgrounding-occluded-windows", "--disable-renderer-backgrounding",
                     first_url])
        deadline = time.monotonic() + wait_s
        while time.monotonic() < deadline:
            if self.client.available():
                return False
            time.sleep(0.3)
        raise CDPError(tr("Chrome запущен, но DevTools не отвечает"))


class BrowserOpenTool(Tool):
    name = "browser_open"
    group = "browser"
    description = "Открыть сайт (url) или поиск Google (query) в Chrome пользователя."
    permission = ToolPermission.LOW
    timeout = 10.0
    parameters = {
        "type": "object",
        "properties": {"url": {"type": "string"}, "query": {"type": "string"}},
        "required": [],
    }

    def __init__(self, spawner: Any = None, chrome: str | None = None) -> None:
        self._spawn = spawner or _proc.spawn
        self._chrome = chrome

    def execute(self, **kwargs: Any) -> ToolResult:
        try:
            if kwargs.get("url"):
                url = normalize_url(str(kwargs["url"]))
            elif kwargs.get("query"):
                url = search_url(str(kwargs["query"]))
            else:
                return ToolResult.failure(tr("Нужен url или query"), tool_name=self.name)
        except ValueError as exc:
            return ToolResult.failure(str(exc), tool_name=self.name)
        exe = self._chrome or find_chrome()
        if exe:
            self._spawn([exe, url])
            return ToolResult.success(data={"opened": url, "browser": "chrome"}, tool_name=self.name)
        webbrowser.open(url)
        return ToolResult.success(data={"opened": url, "browser": "default"}, tool_name=self.name)


def _tab_view(tab: dict[str, Any], index: int) -> dict[str, Any]:
    return {"index": index, "id": tab.get("id"), "title": (tab.get("title") or "")[:120],
            "url": (tab.get("url") or "")[:300]}


class BrowserTabsTool(Tool):
    name = "browser_tabs"
    group = "browser"
    description = ("Вкладки отдельного окна Chrome Jarvis: action=list | open(url) | activate | navigate(url) | "
                   "read (текст страницы) | close; tab — номер из list или часть заголовка/адреса.")
    permission = ToolPermission.LOW
    timeout = 30.0
    parameters = {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["list", "open", "activate", "navigate", "read", "close"]},
            "tab": {"type": "string"},
            "url": {"type": "string"},
        },
        "required": ["action"],
    }

    def __init__(self, chrome: JarvisChrome | None = None) -> None:
        self.chrome = chrome or JarvisChrome()

    def permission_for(self, arguments: dict[str, Any]) -> ToolPermission:
        return ToolPermission.SAFE if arguments.get("action") in ("list", "read") else ToolPermission.LOW

    def _find(self, tabs: list[dict[str, Any]], ref: str) -> dict[str, Any]:
        ref = (ref or "").strip()
        if not tabs:
            raise CDPError(tr("Открытых вкладок нет"))
        if not ref:
            return tabs[0]  # /json/list is ordered by recent activity
        if ref.isdigit() and int(ref) < len(tabs):
            return tabs[int(ref)]
        low = ref.lower()
        exact = [t for t in tabs if (t.get("title") or "").lower() == low]
        if len(exact) == 1:
            return exact[0]
        found =[t for t in tabs if t.get("id") == ref or low in (t.get("title") or "").lower()
                 or low in (t.get("url") or "").lower()]
        if len(found) == 1:
            return found[0]
        if not found:
            raise CDPError(tr("Вкладка «{0}» не найдена", ref))
        raise CDPError(tr("Подходит несколько вкладок: ") + "; ".join((t.get("title") or "")[:50] for t in found[:5]))

    def execute(self, **kwargs: Any) -> ToolResult:
        action = str(kwargs.get("action", "list"))
        try:
            if action == "open":
                url = normalize_url(str(kwargs.get("url") or "")) if kwargs.get("url") else "about:blank"
                was_running = self.chrome.ensure(url)
                if was_running:
                    tab = self.chrome.client.new_tab(url)
                    self.chrome.client.activate(tab["id"])
                return ToolResult.success(data={"opened": url}, tool_name=self.name)
            if not self.chrome.client.available():
                if action == "list":
                    return ToolResult.success(data={"tabs": [], "note": tr("Окно Chrome Jarvis не запущено")},
                                              tool_name=self.name)
                raise CDPError(tr("Окно Chrome Jarvis не запущено (action=open запустит его)"))
            tabs = self.chrome.client.tabs()
            if action == "list":
                return ToolResult.success(data={"tabs": [_tab_view(t, i) for i, t in enumerate(tabs)]},
                                          tool_name=self.name)
            tab = self._find(tabs, str(kwargs.get("tab") or ""))
            if action == "activate":
                self.chrome.client.activate(tab["id"])
            elif action == "close":
                self.chrome.client.close(tab["id"])
            elif action == "navigate":
                url = normalize_url(str(kwargs.get("url") or ""))
                self.chrome.client.call(tab["webSocketDebuggerUrl"], "Page.navigate", {"url": url})
                return ToolResult.success(data={"navigated": url, "tab": tab.get("title")}, tool_name=self.name)
            elif action == "read":
                text = self.chrome.client.evaluate(
                    tab["webSocketDebuggerUrl"],
                    "(document.body ? document.body.innerText : '').slice(0, 60000)", timeout=10) or ""
                text = "\n".join(line.strip() for line in str(text).splitlines() if line.strip())
                return ToolResult.success(data={"title": tab.get("title"), "url": tab.get("url"),
                                                "text": _proc.clip(text, PAGE_TEXT_LIMIT)}, tool_name=self.name)
            else:
                return ToolResult.failure(tr("Неизвестное действие {0}", action), tool_name=self.name)
            return ToolResult.success(data={"action": action, "tab": tab.get("title")}, tool_name=self.name)
        except (CDPError, ValueError, KeyError) as exc:
            return ToolResult.failure(str(exc), tool_name=self.name)


def register_browser_tools(registry: Any, session: Any = None) -> None:
    registry.register(BrowserOpenTool())
    registry.register(BrowserTabsTool())
