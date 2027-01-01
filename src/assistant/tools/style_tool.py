"""reply_style: the user changes how Jarvis answers («отвечай короче», «на вы»)."""
from __future__ import annotations

from typing import Any, Callable

from assistant.agent.style import ADDRESS, LENGTHS, SIR, TONES, ReplyStyle, apply_change
from assistant.i18n import tr
from assistant.tools.base import Tool, ToolPermission, ToolResult


class ReplyStyleTool(Tool):
    name = "reply_style"
    description = (
        "Изменить стиль ответов по просьбе пользователя и сохранить его: длина в чате и голосом, тон, "
        "обращение, свои правила. Вызывай, когда пользователь просит отвечать иначе постоянно "
        "(«отвечай короче», «подробнее», «давай на вы», «без шуток»). Без аргументов — показать текущий стиль."
    )
    parameters = {
        "type": "object",
        "properties": {
            "length": {"type": "string", "enum": list(LENGTHS), "description": "Длина ответов в чате"},
            "voice_length": {"type": "string", "enum": list(LENGTHS), "description": "Длина голосовых ответов"},
            "tone": {"type": "string", "enum": list(TONES)},
            "address": {"type": "string", "enum": list(ADDRESS), "description": "ty = на «ты», vy = на «вы»"},
            "sir": {"type": "string", "enum": list(SIR), "description": "Называть пользователя «сэр»"},
            "custom": {"type": "string", "description": "Свои правила целиком (заменяют прежние); '' — убрать"},
        },
        "required": [],
    }
    permission = ToolPermission.LOW  # only Jarvis' own settings; shown in Настройки
    has_side_effects = False
    timeout = 5.0

    def __init__(self, get_style: Callable[[], ReplyStyle], set_style: Callable[[ReplyStyle], None]) -> None:
        self._get = get_style
        self._set = set_style

    def execute(self, **kwargs: Any) -> ToolResult:
        current = self._get()
        changes = {k: v for k, v in kwargs.items() if k in self.parameters["properties"]}
        if not changes:
            return ToolResult.success(data={"style": current.to_dict()}, tool_name=self.name)
        new, errors = apply_change(current, changes)
        if errors:
            return ToolResult.failure(tr("Неверные значения: ") + "; ".join(errors), tool_name=self.name)
        self._set(new)
        return ToolResult.success(
            data={"style": new.to_dict(), "note": tr("Сохранено; действует со следующего ответа.")},
            tool_name=self.name,
        )
