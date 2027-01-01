"""Reply style ("фильтры общения"): answer length and manner of speaking.

Set in ``[style]`` of the config (GUI: Настройки → Стиль общения) or by the
user in conversation («отвечай короче», «давай на вы») through the
``reply_style`` tool. The style becomes part of the system prompt; voice
answers have their own length because they are listened to, not read.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, fields
from typing import Any

from assistant.i18n import tr

LENGTHS: dict[str, tuple[str, str]] = {
    # key: (label for the GUI, instruction for the model)
    "short": ("Коротко", "Отвечай очень коротко: одно-два предложения, только суть. Подробности — если попросят."),
    "normal": ("Обычно", "Отвечай по делу: обычно два-пять предложений; список — только для шагов и перечислений."),
    "detailed": ("Подробно", "Отвечай развёрнуто: объясняй причины, приводи шаги и примеры, но без воды и повторов."),
}

TONES: dict[str, tuple[str, str]] = {
    "friendly": ("Дружелюбный", "Тон дружелюбный и тёплый, простые слова, можно лёгкую шутку к месту."),
    "business": ("Деловой", "Тон деловой и вежливый: без эмоций, шуток и восклицаний, точные формулировки."),
    "butler": ("Учтивый помощник", "Тон учтивого личного помощника: спокойно, сдержанно, вежливо, "
                                   "с лёгкой суховатой иронией изредка."),
    "casual": ("Разговорный", "Тон разговорный, как у приятеля: просто, живо, без канцелярита."),
}

ADDRESS: dict[str, tuple[str, str]] = {
    "ty": ("На «ты»", "Обращайся к пользователю на «ты»."),
    "vy": ("На «вы»", "Обращайся к пользователю на «вы»."),
}

SIR: dict[str, tuple[str, str]] = {
    "no": ("Нет", "Не называй пользователя «сэр»."),
    "yes": ("Да", "Называй пользователя «сэр»: естественно, не чаще одного раза за ответ."),
}

#: The manner some interface styles have until the user picks another one while they are on.
MANNERS: dict[str, dict[str, str]] = {"classic": {"tone": "business", "address": "vy", "sir": "yes"}}

#: For every answer: talk like a person, not like a log or a form.
LIVE_LANGUAGE = ("Говори живым естественным русским языком, как человек в разговоре, а не как журнал "
                 "событий или анкета. О своих действиях — полными фразами от первого лица: «написал Матвею», "
                 "«открыл браузер», «сейчас поищу», а не «Открыть браузер», «Сообщение контакту Матвей "
                 "отправлено» или «Выполнено: поиск». Имена и слова склоняй по смыслу: «напишу Матвею», "
                 "«нет ответа от Ани», а не «напишу контакту Матвей». Числа согласуй со словами: "
                 "«21 градус», «22 градуса», «11 градусов», «5 минут».")

VOICE_RULES = ("Ответ на голосовой запрос будет озвучен синтезатором речи, пиши для слуха: без markdown, "
               "списков, таблиц, ссылок, кода и эмодзи; без символов и сокращений — °, %, км/ч, ₽, $, «т.е.» "
               "пиши словами («одиннадцать градусов», «сорок процентов», «пять метров в секунду»); время и "
               "даты — как их произносят («в половине третьего», «двадцать второго декабря»); короткие "
               "разговорные предложения, без канцелярита и отглагольных существительных; длинные "
               "результаты — коротко пересказать и предложить показать подробности в окне.")

CUSTOM_LIMIT = 600


@dataclass
class ReplyStyle:
    length: str = "normal"
    voice_length: str = "short"
    tone: str = "friendly"
    address: str = "ty"
    sir: str = "no"
    #: The user's own rules, free text («не извиняйся», «без эмодзи»).
    custom: str = ""

    @classmethod
    def from_config(cls, raw: dict[str, Any] | None) -> ReplyStyle:
        data = dict(raw or {})
        style = cls(**{f.name: str(data[f.name]) for f in fields(cls) if f.name in data})
        return style.normalized()

    def normalized(self) -> ReplyStyle:
        d = ReplyStyle()
        return ReplyStyle(
            length=self.length if self.length in LENGTHS else d.length,
            voice_length=self.voice_length if self.voice_length in LENGTHS else d.voice_length,
            tone=self.tone if self.tone in TONES else d.tone,
            address=self.address if self.address in ADDRESS else d.address,
            sir=self.sir if self.sir in SIR else d.sir,
            custom=" ".join((self.custom or "").split())[:CUSTOM_LIMIT],
        )

    def to_dict(self) -> dict[str, str]:
        return asdict(self)

    def prompt(self) -> str:
        """The STYLE section of the system prompt."""
        parts = [
            tr("СТИЛЬ ОБЩЕНИЯ (задан пользователем; важнее общих правил о длине)."),
            tr("В чате: ") + tr(LENGTHS[self.length][1]),
            tr("Голосом: ") + tr(LENGTHS[self.voice_length][1]) + " " + tr(VOICE_RULES),
            tr(LIVE_LANGUAGE),
            tr(TONES[self.tone][1]),
            tr(ADDRESS[self.address][1]),
            tr(SIR[self.sir][1]),
            tr("Без вступлений вроде «Конечно!» или «Отличный вопрос» и без повторения вопроса."),
        ]
        if self.custom:
            parts.append(tr("Правила пользователя: ") + self.custom)
        parts.append(tr("Если пользователь просит отвечать иначе («короче», «подробнее», «на вы», "
                        "«без шуток») — поменяй стиль через reply_style, а не только в этом ответе."))
        return " ".join(parts)


#: Added to the system message of a voice turn (see Session.channel).
VOICE_TURN_NOTE = ("Этот запрос пришёл голосом: ответ будет озвучен, следуй правилам для голоса. "
                   "Скажи так, как сказал бы человек вслух: живые фразы, склонённые имена, числа и "
                   "единицы словами в правильной форме, без символов.")


def apply_change(style: ReplyStyle, changes: dict[str, Any]) -> tuple[ReplyStyle, list[str]]:
    """Validated update from the reply_style tool. Returns the new style and error notes."""
    errors: list[str] = []
    data = style.to_dict()
    for key, options in (("length", LENGTHS), ("voice_length", LENGTHS), ("tone", TONES), ("address", ADDRESS),
                         ("sir", SIR)):
        value = changes.get(key)
        if value in (None, ""):
            continue
        if value in options:
            data[key] = value
        else:
            errors.append(tr("{0}: допустимо {1}", key, ', '.join(options)))
    if "custom" in changes and changes["custom"] is not None:
        data["custom"] = str(changes["custom"])
    return ReplyStyle(**data).normalized(), errors
