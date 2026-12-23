"""Web chats in the Jarvis Chrome window: ChatGPT, Claude, Gemini.

``web_chat`` opens the chat, sends a message the user dictated, waits for
the answer and reads it back, and copies the answer (or its code block) to
the clipboard, so a chain like «спроси у ChatGPT промпт → скопируй → отдай
Claude Code» runs without touching the computer. The user logs in once in
the Jarvis window; Jarvis never types passwords or solves CAPTCHAs.

Sites change their markup: every element has several selectors, and the
tool says plainly when it cannot find the input or the answer.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Any

from assistant.i18n import tr
from assistant.tools.base import Tool, ToolPermission, ToolResult
from assistant.tools.cdp import CDPError

REPLY_LIMIT = 6000


@dataclass(frozen=True)
class Site:
    url: str
    match: str
    inputs: tuple[str, ...]
    send: tuple[str, ...]
    stop: tuple[str, ...]
    replies: tuple[str, ...]


SITES = {
    "chatgpt": Site(
        url="https://chatgpt.com/", match="chatgpt.com",
        inputs=("#prompt-textarea", 'textarea[name="prompt"]', 'div[contenteditable="true"]', "form textarea"),
        send=('[data-testid="send-button"]', 'button[aria-label*="Send"]', 'button[aria-label*="Enviar"]', 'button[aria-label*="Отправ"]',
              'button[aria-label*="Надісл"]', 'form button[type="submit"]'),
        stop=('[data-testid="stop-button"]', 'button[aria-label*="Stop"]', 'button[aria-label*="Останов"]',
              'button[aria-label*="Detener"]',
              'button[aria-label*="Зупин"]'),
        replies=('[data-response-body]', '[data-markdown-text-style="assistant-message"]',
                 '[data-transcript-key^="assistant"]', '[data-message-author-role="assistant"]',
                 'article[data-testid^="conversation-turn"]', '.agent-turn')),
    "claude": Site(
        url="https://claude.ai/new", match="claude.ai",
        inputs=('div[contenteditable="true"]', "textarea"),
        send=('button[aria-label*="Send"]', 'button[aria-label*="Отправ"]', 'button[aria-label*="Enviar"]'),
        stop=('button[aria-label*="Stop"]', 'button[aria-label*="Detener"]'),
        replies=(".font-claude-response", '[data-is-streaming]', ".font-claude-message")),
    "gemini": Site(
        url="https://gemini.google.com/app", match="gemini.google.com",
        inputs=('div[contenteditable="true"]', "rich-textarea div", "textarea"),
        send=('button[aria-label*="Send"]', 'button[aria-label*="Отправ"]', 'button[aria-label*="Enviar"]',
              "button.send-button"),
        stop=('button[aria-label*="Stop"]', 'button[aria-label*="Detener"]'),
        replies=("message-content", ".model-response-text")),
}

_JS_FIRST = """(sels => { for (const s of sels) { const e = document.querySelector(s); if (e && e.offsetParent !== null) return s; } return null; })"""


_JS_STILL_TYPED = """(e => !!e && ((e.value || e.innerText || '').trim().length > 0))(document.querySelector(SEL))"""


def _first(page: Any, selectors: tuple[str, ...]) -> str | None:
    return page.evaluate(f"{_JS_FIRST}({json.dumps(list(selectors))})")


def _replies_js(site: Site) -> str:
    return f"""(sels => {{
      for (const s of sels) {{
        const all = document.querySelectorAll(s);
        if (all.length) {{
          const last = all[all.length - 1];
          const codes = [...last.querySelectorAll('pre')].map(p => (p.querySelector('code') || p).innerText);
          return {{count: all.length, text: last.innerText, codes}};
        }}
      }}
      return {{count: 0, text: '', codes: []}};
    }})({json.dumps(list(site.replies))})"""


class WebChatTool(Tool):
    name = "web_chat"
    group = "webchat"
    description = ("Веб-чат с ИИ в окне Chrome Jarvis (site: chatgpt | claude | gemini): action = open | send "
                   "(text — сообщение пользователя, отправить и дождаться ответа) | read (последний ответ) | copy "
                   "(последний ответ в буфер обмена; part=code — только блок кода, например промпт). Ответ "
                   "перескажи кратко. Если просит вход — попроси пользователя войти в открытом окне.")
    permission = ToolPermission.LOW
    timeout = 240.0
    parameters = {"type": "object", "properties": {
        "action": {"type": "string", "enum": ["open", "send", "read", "copy"]},
        "site": {"type": "string", "enum": list(SITES)},
        "text": {"type": "string"},
        "from_clipboard": {"type": "boolean", "description": "отправить текст из буфера обмена"},
        "part": {"type": "string", "enum": ["all", "code"]}}, "required": ["action"]}

    def __init__(self, driver: Any = None, clipboard: Any = None, wait_s: float = 180.0) -> None:
        if driver is None:
            from assistant.tools.webdrive import WebDriver

            driver = WebDriver()
        if clipboard is None:
            from assistant.tools.clipboard import Clipboard

            clipboard = Clipboard()
        self.driver = driver
        self.clipboard = clipboard
        self.wait_s = wait_s

    def permission_for(self, arguments: dict[str, Any]) -> ToolPermission:
        # sending puts the user's words on a third-party site
        return ToolPermission.MEDIUM if arguments.get("action") == "send" else ToolPermission.LOW

    def risk_note(self, arguments: dict[str, Any]) -> str:
        if arguments.get("action") == "send":
            return tr("Текст будет отправлен в {0}.", arguments.get('site') or 'chatgpt')
        return ""

    def execute(self, **kwargs: Any) -> ToolResult:
        site_name = str(kwargs.get("site") or "chatgpt")
        site = SITES.get(site_name)
        if site is None:
            return ToolResult.failure(tr("Неизвестный сайт {0}", site_name), tool_name=self.name)
        action = str(kwargs.get("action") or "")
        try:
            page = self.driver.page(site.url, site.match)
            if action == "open":
                page.show()
                return ToolResult.success(data={"opened": site.url}, tool_name=self.name)
            if action == "send":
                text = str(kwargs.get("text") or "")
                if kwargs.get("from_clipboard"):
                    text = str(self.clipboard.read().get("text") or "")
                if not text.strip():
                    return ToolResult.failure(tr("Нечего отправлять"), tool_name=self.name)
                return self._send(page, site, text)
            reply = page.evaluate(_replies_js(site)) or {}
            if not reply.get("count"):
                return ToolResult.failure(tr("Ответа на странице нет"), tool_name=self.name)
            if action == "read":
                return ToolResult.success(data={"reply": reply["text"][:REPLY_LIMIT]}, tool_name=self.name)
            if action == "copy":
                return self._copy(reply, str(kwargs.get("part") or "all"))
            return ToolResult.failure(tr("Неизвестное действие {0}", action), tool_name=self.name)
        except CDPError as exc:
            return ToolResult.failure(f"{site_name}: {exc}", tool_name=self.name)

    def _send(self, page: Any, site: Site, text: str) -> ToolResult:
        field = _first(page, site.inputs)
        if field is None:
            page.show()
            return ToolResult.failure(tr("Не нашёл поле ввода: возможно, нужно войти или закрыть окно на сайте — "
                                         "окно открыто"), tool_name=self.name)
        # a hidden (minimized) tab does not send: the chat is shown, the user follows it anyway
        page.show()
        before = (page.evaluate(_replies_js(site)) or {}).get("count", 0)
        if not page.insert_text(field, text, replace=True):
            return ToolResult.failure(tr("Не удалось ввести текст"), tool_name=self.name)
        still_typed = _JS_STILL_TYPED.replace("SEL", json.dumps(field))
        for attempt in range(3):
            time.sleep(0.6 + 0.4 * attempt)  # the send button turns on a moment after the text
            button = _first(page, site.send)
            if button is None or not page.click(button):
                page.press_enter()
            time.sleep(1.0)
            if not page.evaluate(still_typed):
                break
        else:
            # Enter only made a new line: submit the form the field belongs to
            page.evaluate(f"(e => e && e.form && e.form.requestSubmit())(document.querySelector({json.dumps(field)}))")
        reply = self._wait_reply(page, site, before)
        if reply is None:
            return ToolResult.failure(tr("Ответ не пришёл вовремя (откройте окно, чтобы посмотреть)"),
                                      tool_name=self.name)
        return ToolResult.success(data={"sent": True, "reply": reply["text"][:REPLY_LIMIT],
                                        "code_blocks": len(reply.get("codes") or [])}, tool_name=self.name)

    def _wait_reply(self, page: Any, site: Site, before: int) -> dict[str, Any] | None:
        deadline = time.monotonic() + self.wait_s
        last, stable = "", 0
        while time.monotonic() < deadline:
            time.sleep(1.0)
            reply = page.evaluate(_replies_js(site)) or {}
            generating = _first(page, site.stop) is not None
            if reply.get("count", 0) > before and reply.get("text"):
                stable = stable + 1 if reply["text"] == last else 0
                last = reply["text"]
                if not generating and stable >= 2:
                    return reply
        return None

    def _copy(self, reply: dict[str, Any], part: str) -> ToolResult:
        codes = [c for c in reply.get("codes") or [] if c.strip()]
        if part == "code":
            if not codes:
                return ToolResult.failure(tr("В ответе нет блока кода; скопировать весь ответ? (part=all)"),
                                          tool_name=self.name)
            text = max(codes, key=len)
        else:
            text = reply.get("text") or ""
        self.clipboard.copy_text(text)
        return ToolResult.success(data={"copied_chars": len(text), "preview": text[:300]}, tool_name=self.name)


def register_webchat_tools(registry: Any, session: Any = None) -> None:
    registry.register(WebChatTool())
