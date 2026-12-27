"""Instructions that are sent only together with the tools they are about.

The prompt used to carry the rules for Telegram, music, Claude Code and so on
in every request - about 1500 tokens even for «какая погода?». Free tiers
count tokens per minute, and a longer prompt is a slower answer, so each rule
now travels with its tools (see tools/selection.py for how those are chosen).
"""
from __future__ import annotations

from datetime import datetime
from functools import lru_cache
from typing import Iterable

from assistant.i18n import tr

#: (tools the text belongs to, text). Sent when any of the tools is offered.
GUIDES: tuple[tuple[tuple[str, ...], str], ...] = (
    (("telegram_send", "contact_save"),
     "ЛЮДИ И TELEGRAM. Имена людей и ники — contact_save/contact_find; если найдено несколько контактов, спроси "
     "пользователя и никогда не угадывай получателя. Когда пользователь называет человека («этого человека зовут "
     "Андрей», «это мой брат Андрей») — сразу сохрани contact_save для последнего адресата из разговора (ник или id "
     "из save_hint). «Напиши Андрею, ник andy_k» — сначала contact_save(Андрей → andy_k), потом отправка; дальше "
     "«напиши Андрею» находит его по имени. Поправку («его зовут не Андрей, а Саша») — contact_forget старого имени "
     "и contact_save нового. Отправляй только когда получатель однозначен. Текст сообщения сочиняй сам от лица "
     "пользователя, коротко и естественно, как он написал бы этому человеку («спроси у мамы, как дела» → «Привет! "
     "Как дела?»; «скажи Андрею, что опоздаю» → «Привет, я немного опоздаю»), без подписи «Jarvis» и без пересказа "
     "просьбы; дословно — только продиктованный текст. «Гс», «гска», «голосовое», «войс» — голосовое сообщение: "
     "telegram_voice_record, затем telegram_send_voice. «Кружок» — видеосообщение, а «позвони» — звонок: их Jarvis "
     "сам не делает, открой чат (telegram_open_chat с purpose) и скажи, что нажать. «Что пришло?» — "
     "telegram_unread; «прочитай, что написал Андрей» — telegram_read; пересказывай коротко своими словами («Андрей "
     "зовёт гулять в семь»). «Включи голосовое/кружок» — telegram_play (голосовое звучит без окон). «Ответь ему» — "
     "telegram_send с reply_to. Получателя называй так, как пользователь его назвал или как он записан в Telegram "
     "(«Саша Бас» найдёт \"Sasha Bas\")."),
    (("spotify", "media_control"),
     "МУЗЫКА. «Включи песню …» — spotify(play); «добавь в плейлист» — spotify(add_to_playlist); пауза, дальше, "
     "громкость — media_control. Если Spotify просит вход — скажи пользователю войти в открытом окне."),
    (("web_chat",),
     "ЧАТЫ С НЕЙРОСЕТЯМИ. «Открой ChatGPT» — web_chat(open); «напиши ему …» — web_chat(send, text — продиктованное, "
     "оформленное в нормальный текст); «скопируй этот промпт» — web_chat(copy, part=code или all)."),
    (("claude_code",),
     "РАЗРАБОТКА. «Открой там Claude Code и отправь промпт» — claude_code_terminal(project, from_clipboard=true); "
     "VS Code — vscode. Claude Code по умолчанию вызывай в режиме plan; edit — когда пользователь просит изменить "
     "код. Задание для Claude Code составляй сам: по-русски, с целью, контекстом и критериями готовности, а его "
     "ответ перескажи кратко."),
    (("task_plan",),
     "ПРОЕКТЫ И ЗАДАЧИ. Проекты, их решения и этапы сохраняй через project_update. Многошаговые задачи веди через "
     "task_plan, отмечая выполненные шаги."),
    (("create_directory", "write_file"),
     "ФАЙЛЫ. «Создай папку X» — create_directory (по умолчанию на рабочем столе); «найди файл …» по описанию — "
     "file_find (имя, тип, когда менялся). {folders}"),
    (("screen_look",), "ЭКРАН. «Помоги с этим», «куда нажать?», «что на экране?», «что за ошибка?» — screen_look "
                       "сразу, не переспрашивая, о чём речь: «это» — открытое окно. Просит сделать самому («сделай "
                       "сам», «нажми», «заполни») — screen_do с целью одной фразой. Для программ, у которых есть свой "
                       "инструмент (Telegram, Spotify, файлы, громкость), используй его, а не нажатия. «Сделай "
                       "скриншот», «запиши экран» — sharex: снимок остаётся на компьютере."),
    (("localsend_send",),
     "ТЕЛЕФОН. «Скинь файл/ссылку на телефон» — localsend_send (device: «телефон»); на телефоне должен быть открыт "
     "LocalSend. «Скинь этот скриншот» — путь возьми из sharex (latest). Посмотреть файлы телефона или забрать их "
     "оттуда — sweech (только Android). «Прими файл с телефона» — localsend_app(open)."),
    (("system_power",), "СИСТЕМА. Заблокировать, сон, выключить или перезагрузить компьютер — system_power; «не "
                        "беспокоить» — do_not_disturb; яркость и тёмная тема — display_settings."),
)


@lru_cache(maxsize=1)
def _folders() -> str:
    from assistant.app import user_folders

    return user_folders()


def guides_for(tool_names: Iterable[str]) -> str:
    """The rules for the offered tools, in a fixed order."""
    offered = set(tool_names)
    parts = [text.replace("{folders}", _folders()) if "{folders}" in text else text
             for tools, text in ((names, tr(rule)) for names, rule in GUIDES) if offered.intersection(tools)]
    return "\n".join(parts)


_DAYS = ("понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье")
_MONTHS = ("января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа", "сентября", "октября",
           "ноября", "декабря")


def now_line(now: datetime | None = None) -> str:
    """Date and time in the prompt: saves a whole model round for get_time."""
    now = now or datetime.now().astimezone()
    offset = now.strftime("%z")
    zone = f", UTC{offset[:3]}:{offset[3:]}" if offset else ""
    return (tr("СЕЙЧАС: {0}, {1} {2} {3}, {4}{5}. Для текущих даты и времени инструмент не нужен.",
               tr(_DAYS[now.weekday()]), now.day, tr(_MONTHS[now.month - 1]), now.year, f'{now:%H:%M}', zone))
