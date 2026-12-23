"""Driving pages of the Jarvis Chrome window (DevTools Protocol).

Used for sites the user asked Jarvis to work in on their behalf: the
Spotify web player and web chats such as ChatGPT. Everything happens in
the separate Jarvis Chrome profile (browser.py), never in the user's own
browser profile, and only through DevTools: real mouse events at element
positions and text insertion into a focused field. No keystrokes are sent
to other windows.

Limits kept on purpose: no typing into password fields, no CAPTCHA
solving — logins stay with the user (the window is shown and the tool says
so).
"""
from __future__ import annotations

import json
import time
from typing import Any, Callable

from assistant.i18n import tr
from assistant.tools.browser import JarvisChrome
from assistant.tools.cdp import CDPError


class Page:
    def __init__(self, driver: WebDriver, tab: dict[str, Any]) -> None:
        self.driver = driver
        self.tab = tab

    @property
    def ws(self) -> str:
        return self.tab["webSocketDebuggerUrl"]

    def call(self, method: str, params: dict[str, Any] | None = None, timeout: float = 15.0) -> dict[str, Any]:
        return self.driver.chrome.client.call(self.ws, method, params or {}, timeout)

    def evaluate(self, expression: str, timeout: float = 15.0) -> Any:
        return self.driver.chrome.client.evaluate(self.ws, expression, timeout)

    def wait_value(self, expression: str, ready: Callable[[Any], bool], timeout: float = 15.0,
                   every: float = 0.4) -> Any:
        """Evaluate until ``ready(value)``; the last value after ``timeout``."""
        deadline = time.monotonic() + timeout
        value = None
        while True:
            try:
                value = self.evaluate(expression)
            except CDPError:
                value = None  # the page is navigating
            if ready(value) or time.monotonic() >= deadline:
                return value
            time.sleep(every)

    def navigate(self, url: str, wait_s: float = 15.0) -> None:
        self.call("Page.navigate", {"url": url})
        time.sleep(0.5)
        self.wait_value("document.readyState", lambda s: s in ("interactive", "complete"), wait_s)

    def show(self) -> None:
        """Bring the tab and its window to the front (for a login)."""
        self.driver.chrome.client.activate(self.tab["id"])
        try:
            win = self.call("Browser.getWindowForTarget", {"targetId": self.tab["id"]})
            self.call("Browser.setWindowBounds", {"windowId": win["windowId"], "bounds": {"windowState": "normal"}})
        except CDPError:
            pass

    # --- elements ---------------------------------------------------------------------

    def _center(self, selector: str, index: int = 0) -> tuple[float, float] | None:
        js = f"""(() => {{
          const el = document.querySelectorAll({json.dumps(selector)})[{int(index)}];
          if (!el) return null;
          el.scrollIntoView({{block: 'center'}});
          const r = el.getBoundingClientRect();
          return [r.left + r.width / 2, r.top + r.height / 2];
        }})()"""
        point = self.evaluate(js)
        return (float(point[0]), float(point[1])) if point else None

    def _mouse(self, x: float, y: float, button: str = "left", clicks: int = 1) -> None:
        self.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y})
        for n in range(1, clicks + 1):
            for kind in ("mousePressed", "mouseReleased"):
                self.call("Input.dispatchMouseEvent", {"type": kind, "x": x, "y": y, "button": button,
                                                       "clickCount": n})

    def click(self, selector: str, index: int = 0) -> bool:
        point = self._center(selector, index)
        if point is None:
            return False
        self._mouse(*point)
        return True

    def click_first(self, selectors: list[str]) -> bool:
        return any(self.click(s) for s in selectors)

    def dblclick(self, selector: str) -> bool:
        point = self._center(selector)
        if point is None:
            return False
        self._mouse(*point, clicks=2)
        return True

    def context_menu(self, selector: str) -> bool:
        point = self._center(selector)
        if point is None:
            return False
        self._mouse(*point, button="right")
        time.sleep(0.5)
        return True

    def click_text(self, texts: list[str], scope: str = "body", partial: bool = False,
                   exclude: tuple[str, ...] = ()) -> bool:
        """Click the smallest visible element in ``scope`` whose text matches one of ``texts``.

        Only the first line counts (menus append shortcut letters), case and ё ignored;
        elements whose text is in ``exclude`` are never clicked.
        """
        js = f"""(() => {{
          const norm = s => (s || '').trim().split('\\n')[0].trim().toLowerCase().replace(/ё/g, 'е');
          const wanted = {json.dumps([t.lower().replace("ё", "е") for t in texts])};
          const skip = {json.dumps([t.lower().replace("ё", "е") for t in exclude])};
          const partial = {json.dumps(partial)};
          const roots = document.querySelectorAll({json.dumps(scope)});
          let best = null;
          for (const root of roots) for (const el of root.querySelectorAll('button, [role="menuitem"], a, span, div, li')) {{
            const t = norm(el.innerText);
            if (!t || el.offsetParent === null || skip.includes(t)) continue;
            const ok = wanted.some(w => partial ? t.includes(w) : t === w);
            if (ok && (!best || el.innerText.length <= best.innerText.length)) best = el;
          }}
          if (!best) return null;
          best.scrollIntoView({{block: 'center'}});
          const r = best.getBoundingClientRect();
          return [r.left + r.width / 2, r.top + r.height / 2];
        }})()"""
        point = self.evaluate(js)
        if not point:
            return False
        self._mouse(float(point[0]), float(point[1]))
        return True

    def texts(self, selector: str) -> list[str]:
        js = f"[...document.querySelectorAll({json.dumps(selector)})].map(e => e.innerText.trim()).filter(Boolean)"
        return list(self.evaluate(js) or [])

    def insert_text(self, selector: str, text: str, replace: bool = False) -> bool:
        """Focus a text field (never a password field) and insert ``text`` as if typed.

        ``replace`` first selects what is there (a restored draft), so the text replaces it.
        """
        js = f"""(() => {{
          const el = document.querySelector({json.dumps(selector)});
          if (!el || el.type === 'password') return false;
          el.focus();
          return true;
        }})()"""
        if not self.evaluate(js):
            return False
        if replace:
            for kind in ("keyDown", "keyUp"):  # Ctrl+A inside the field
                self.call("Input.dispatchKeyEvent", {"type": kind, "key": "a", "code": "KeyA", "modifiers": 2,
                                                     "windowsVirtualKeyCode": 65})
        self.call("Input.insertText", {"text": text})
        return True

    def press_key(self, key: str, code: str, key_code: int) -> None:
        for kind in ("keyDown", "keyUp"):
            self.call("Input.dispatchKeyEvent", {"type": kind, "key": key, "code": code,
                                                 "windowsVirtualKeyCode": key_code})

    def press_enter(self) -> None:
        self.press_key("Enter", "Enter", 13)

    def press_escape(self) -> None:
        self.press_key("Escape", "Escape", 27)


class WebDriver:
    def __init__(self, chrome: JarvisChrome | None = None) -> None:
        self.chrome = chrome or JarvisChrome()

    def find_tab(self, match: str) -> dict[str, Any] | None:
        for tab in self.chrome.client.tabs():
            if tab.get("type", "page") == "page" and match in (tab.get("url") or ""):
                return tab
        return None

    def page(self, url: str, match: str) -> Page:
        """The tab whose address contains ``match``; opened (in the background if possible) when missing."""
        was_running = self.chrome.ensure(url)
        tab = self.find_tab(match)
        if tab is None and was_running:
            self.chrome.client.new_tab(url)
            time.sleep(1.0)
            tab = self.find_tab(match)
        deadline = time.monotonic() + 15
        while tab is None and time.monotonic() < deadline:
            time.sleep(0.5)
            tab = self.find_tab(match)
        if tab is None:
            raise CDPError(tr("не удалось открыть {0}", url))
        page = Page(self, tab)
        page.wait_value("document.readyState", lambda s: s == "complete", 20)
        return page
