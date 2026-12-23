"""«Что у меня на экране?»: a screenshot described by a vision model.

The screenshot (whole screen or the active window) is sent to a cloud
vision model, so the tool is MEDIUM risk and says so in the confirmation.
Models: ``[vision] chain`` in providers.toml (free tiers: Groq Qwen 3.8 reads
images in about a second; NVIDIA Nemotron VL as a fallback). Nothing is
saved to disk.
"""
from __future__ import annotations

import base64
import io
import logging
from typing import Any, Callable

from assistant.i18n import tr
from assistant.tools.base import Tool, ToolPermission, ToolResult

logger = logging.getLogger(__name__)

ENDPOINTS = {"groq": "https://api.groq.com/openai/v1/chat/completions",
             "nvidia": "https://integrate.api.nvidia.com/v1/chat/completions"}
DEFAULT_CHAIN = ("groq:qwen/qwen3.8-27b", "nvidia:nvidia/nemotron-3.5-super-vl-120b-a12b")
MAX_SIDE = 1600


def grab(area: str = "screen") -> bytes:
    """JPEG of the primary screen or of the foreground window."""
    from PIL import ImageGrab

    bbox = None
    if area == "window":
        import ctypes
        from ctypes import wintypes

        hwnd = ctypes.windll.user32.GetForegroundWindow()
        rect = wintypes.RECT()
        if hwnd and ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            bbox = (rect.left, rect.top, rect.right, rect.bottom)
    image = ImageGrab.grab(bbox=bbox).convert("RGB")
    image.thumbnail((MAX_SIDE, MAX_SIDE))
    buf = io.BytesIO()
    image.save(buf, "JPEG", quality=80)
    return buf.getvalue()


class VisionClient:
    def __init__(self, providers: Any = None, chain: tuple[str, ...] = DEFAULT_CHAIN,
                 post: Callable[..., Any] | None = None) -> None:
        self.providers = providers
        self.chain = chain
        self._post = post

    def describe(self, jpeg: bytes, question: str) -> tuple[str, str]:
        """(answer, model) — the first model in the chain that answers."""
        from assistant.llm import http

        post = self._post or http.post_json
        url_image = "data:image/jpeg;base64," + base64.b64encode(jpeg).decode()
        errors = []
        for entry in self.chain:
            provider, _, model = entry.partition(":")
            if provider not in ENDPOINTS or self.providers is None:
                continue
            try:
                pool = self.providers.pool(provider)
            except KeyError:
                continue
            if not pool.has_keys:
                continue
            payload = {"model": model, "max_tokens": 700, "messages": [{"role": "user", "content": [
                {"type": "text", "text": question},
                {"type": "image_url", "image_url": {"url": url_image}}]}]}

            def call(key: Any, payload: dict[str, Any] = payload, provider: str = provider) -> Any:
                return post(ENDPOINTS[provider], payload, timeout=60,
                            headers={"Authorization": f"Bearer {key.reveal()}"})

            try:
                body = pool.call(call)
                text = body["choices"][0]["message"]["content"] or ""
                if text.strip():
                    return text.strip(), entry
            except Exception as exc:  # next model
                errors.append(f"{entry}: {type(exc).__name__}")
                logger.info("vision %s failed: %s", entry, exc)
        raise RuntimeError(tr("модели для картинок недоступны (") + "; ".join(errors or [tr("нет ключей")]) + ")")


class ScreenTool(Tool):
    name = "screen_look"
    group = "screen"
    description = ("Посмотреть на экран пользователя и ответить на вопрос о нём («что у меня на экране?», "
                   "«что за ошибка?», «переведи, что тут написано»): area = screen | window (активное окно). "
                   "question — что нужно узнать.")
    permission = ToolPermission.MEDIUM
    timeout = 120.0
    has_side_effects = False
    parameters = {"type": "object", "properties": {
        "question": {"type": "string"}, "area": {"type": "string", "enum": ["screen", "window"]}},
        "required": []}

    def __init__(self, vision: VisionClient | None = None, grabber: Callable[[str], bytes] | None = None) -> None:
        self.vision = vision or VisionClient()
        self._grab = grabber or grab

    def risk_note(self, arguments: dict[str, Any]) -> str:
        what = tr("активного окна") if arguments.get("area") == "window" else tr("экрана")
        return tr("Снимок {0} будет отправлен облачной модели для картинок (Groq / NVIDIA).", what)

    def confirm_phrase(self, arguments: dict[str, Any]) -> str:
        return tr("Отправляю снимок экрана модели, чтобы посмотреть. Можно?")

    def execute(self, **kwargs: Any) -> ToolResult:
        question = str(kwargs.get("question") or tr("Опиши, что на экране, коротко и по делу."))
        try:
            jpeg = self._grab(str(kwargs.get("area") or "screen"))
        except Exception as exc:
            return ToolResult.failure(tr("Не удалось сделать снимок: {0}", exc), tool_name=self.name)
        prompt = (tr("Это снимок экрана компьютера пользователя. Ответь по-русски на вопрос: ") + question +
                  tr(" Если на экране текст на другом языке — переведи нужное."))
        try:
            answer, model = self.vision.describe(jpeg, prompt)
        except Exception as exc:
            return ToolResult.failure(str(exc), tool_name=self.name)
        return ToolResult.success(data={"answer": answer, "model": model}, tool_name=self.name)


def register_screen_tools(registry: Any, session: Any = None) -> None:
    registry.register(ScreenTool())
