"""Telegram messaging tools.

Recipient resolution never guesses:

1. saved contacts (``contact_save``: "Андрей — это @andrey в Telegram");
2. with a Telethon login: an ``@username`` lookup or the user's own chats
   (exact name first, then word-prefix match tolerant to Russian
   inflection);
3. several candidates -> the call is refused with the list, so the
   assistant asks the user; nothing found -> refused as well.

Every send is HIGH risk and is confirmed in a dialog that shows the
resolved recipient (name, @username) and the exact text.

Without Telethon (no API keys or not logged in) ``telegram_send`` falls back
to ``tg://resolve?domain=<username>``: Telegram Desktop opens the chat and
the text is copied to the clipboard. The user pastes and presses Enter
themselves; Jarvis never types into other windows.
"""
from __future__ import annotations

import logging
import os
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from assistant.i18n import tr
from assistant.tools.base import Tool, ToolPermission, ToolResult
from assistant.tools.telegram_service import Peer, TelegramError, TelegramService, match_peers

logger = logging.getLogger(__name__)

MAX_TEXT = 4000
#: The user's own chat («Избранное», Saved Messages): safe for trying things out.
_SAVED_MESSAGES = {"избранное", "в избранное", "себе", "мне", "saved messages", "me", "сохранённые",
                   "сохраненные", "mensajes guardados", "guardados", "a mí", "a mi", "mí", "a mí mismo"}
_USERNAME = re.compile(r"^@?([A-Za-z][A-Za-z0-9_]{3,31})$")
_PHONE = re.compile(r"^\+?\d{7,15}$")


@dataclass
class Target:
    display: str
    peer: Peer | None = None  # set when sending through Telethon
    username: str = ""
    phone: str = ""
    #: The name the user gave this person (contact_save), e.g. «Андрей» for @andy_k.
    saved_name: str = ""

    @property
    def spoken_name(self) -> str:
        if self.saved_name:
            return self.saved_name
        if self.peer is not None:
            return self.peer.name
        return re.split(r" [(\[]", self.display)[0]

    @property
    def kind(self) -> str:
        return self.peer.kind if self.peer is not None else "user"

    @property
    def via(self) -> str:
        return "telethon" if self.peer is not None else "link"


class RecipientResolver:
    TTL = 300.0

    def __init__(self, service: TelegramService, session: Any = None) -> None:
        self.service = service
        self.session = session
        self._cache: dict[str, tuple[float, Target | None, str]] = {}

    def resolve(self, recipient: str) -> tuple[Target | None, str]:
        """(target, "") or (None, reason the call cannot proceed)."""
        key = recipient.strip().lower()
        hit = self._cache.get(key)
        if hit and time.monotonic() - hit[0] < self.TTL:
            return hit[1], hit[2]
        target, error = self._resolve(recipient.strip())
        if target is not None and not target.saved_name:
            target.saved_name = self._saved_name(target)
        self._cache[key] = (time.monotonic(), target, error)
        return target, error

    def _saved_name(self, target: Target) -> str:
        """The user's name for a chat addressed by @username / id («Андрей» for @andy_k)."""
        contacts = getattr(self.session, "contacts", None)
        if contacts is None:
            return ""
        handles = [h for h in (target.username, target.phone,
                               f"id:{target.peer.id}" if target.peer is not None else "") if h]
        for handle in handles:
            found = contacts.find_handle("telegram", handle)
            if found:
                return found[0].name
        return ""

    def forget(self, recipient: str) -> None:
        self._cache.pop(recipient.strip().lower(), None)

    def _resolve(self, recipient: str) -> tuple[Target | None, str]:
        if not recipient:
            return None, tr("не указан получатель")
        if recipient.lower().strip("«»\"' ") in _SAVED_MESSAGES:
            if not self.service.ready():
                return None, tr("«Избранное» доступно только после входа в Telegram")
            me = self.service.lookup_username("me")
            if me is None:
                return None, tr("не удалось открыть «Избранное»")
            return Target(display=tr("Избранное"), peer=me, username=me.username, saved_name=tr("Избранное")), ""
        username = ""
        phone = ""
        peer_id = 0
        saved = ""
        display = recipient
        m = _USERNAME.match(recipient)
        if recipient.startswith("@") and m:
            username = m.group(1)
        elif _PHONE.match(recipient.replace(" ", "")):
            phone = recipient.replace(" ", "")
        elif self.session is not None:
            contacts = self.session.contacts.resolve(recipient, "telegram")
            handles = {c.username.lstrip("@").lower(): c for c in contacts if c.username}
            if len(handles) > 1:
                names = ", ".join(f"{c.name} (@{c.username.lstrip('@')})" for c in handles.values())
                return None, tr("получатель «{0}» неоднозначен среди контактов: {1}. Уточните, кому",
                                recipient, names)
            if handles:
                contact = next(iter(handles.values()))
                handle = contact.username.strip()
                display = saved = contact.name
                if _PHONE.match(handle.replace(" ", "")):
                    phone = handle.replace(" ", "")
                elif re.fullmatch(r"id:-?\d+", handle):
                    peer_id = int(handle[3:])  # a chat without @username, saved by its id
                else:
                    username = handle.lstrip("@")
        ready = self.service.ready()
        if ready:
            if peer_id:
                peer = self.service.peer_by_id(peer_id)
                if peer is None:
                    return None, tr("чат «{0}» (id {1}) больше не найден в Telegram", saved, peer_id)
                return Target(display=peer.label(), peer=peer, username=peer.username, saved_name=saved), ""
            if username or phone:
                peer = self.service.lookup_username(username or phone)
                if peer is None:
                    return None, tr("в Telegram не найден {0}", '@' + username if username else phone)
                return Target(display=peer.label(), peer=peer, username=peer.username, saved_name=saved), ""
            matches = match_peers(self.service.dialogs(), recipient)
            users = [p for p in matches if p.kind == "user"] or matches
            if len(users) == 1:
                return Target(display=users[0].label(), peer=users[0], username=users[0].username), ""
            if len(users) > 1:
                names = "; ".join(p.label() for p in users[:6])
                return None, tr("под «{0}» подходят несколько чатов: {1}. Уточните, кому", recipient, names)
            return None, (tr("чат «{0}» не найден. Сохраните контакт (contact_save) с его @username", recipient))
        if username or phone:
            if username:
                shown = f"@{username}" if display.lstrip("@").lower() == username.lower() else f"{display} (@{username})"
            else:
                shown = f"{display} ({phone})" if display != phone else phone
            return Target(display=shown, username=username, phone=phone, saved_name=saved), ""
        return None, (tr("не знаю, кто такой «{0}» в Telegram. Нужен @username (сохраните контакт) или "
                         "вход в Telegram в настройках Jarvis",
                         recipient))


def _who(target: Target) -> str:
    """«Андрей — Andy K (@andy_k)» when the user named this person, else the Telegram label."""
    if target.saved_name and not target.display.startswith(target.saved_name):
        return f"{target.saved_name} — {target.display}"
    return target.display


def _save_hint(target: Target) -> dict[str, Any]:
    """Tell the model how to remember a person the user has not named yet."""
    if target.saved_name or target.kind != "user":
        return {}
    handle = f"@{target.username}" if target.username else (
        f"id:{target.peer.id}" if target.peer is not None else target.phone)
    return {"contact_saved": False,
            "save_hint": (tr("Имя этого человека не сохранено. Если пользователь скажет, как его зовут "
                             "(«это Андрей»), вызови contact_save(name=<имя>, app='telegram', "
                             "username='{0}').",
                             handle))}


def copy_to_clipboard(text: str) -> bool:
    try:
        import win32clipboard  # type: ignore
        import win32con  # type: ignore

        win32clipboard.OpenClipboard()
        try:
            win32clipboard.EmptyClipboard()
            win32clipboard.SetClipboardData(win32con.CF_UNICODETEXT, text)
        finally:
            win32clipboard.CloseClipboard()
        return True
    except Exception as exc:
        logger.info("clipboard unavailable: %s", type(exc).__name__)
        return False


def tg_link(target: Target) -> str:
    if target.username:
        return f"tg://resolve?domain={target.username}"
    if target.phone:
        return f"tg://resolve?phone={target.phone.lstrip('+')}"
    if target.peer is not None and target.peer.kind == "user":
        return f"tg://user?id={target.peer.id}"  # Telegram Desktop opens known users by id
    return ""


class TelegramSendTool(Tool):
    name = "telegram_send"
    group = "messaging"
    description = ("Отправить текстовое сообщение в Telegram. recipient — имя контакта/чата или @username "
                   "(не угадывай: если не уверен, спроси пользователя). text — готовое сообщение от лица "
                   "пользователя, как написал бы он сам: «спроси у мамы, как дела» → «Привет! Как дела?», "
                   "а не пересказ просьбы; дословно — только если пользователь продиктовал текст («напиши: …»). "
                   "Перед отправкой показывается подтверждение.")
    permission = ToolPermission.HIGH
    timeout = 60.0
    parameters = {
        "type": "object",
        "properties": {"recipient": {"type": "string"}, "text": {"type": "string"},
                       "reply_to": {"type": "integer", "description": "id сообщения, на которое ответить (из telegram_read)"}},
        "required": ["recipient", "text"],
    }

    def __init__(self, resolver: RecipientResolver, opener: Callable[[str], Any] | None = None,
                 clipboard: Callable[[str], bool] | None = None) -> None:
        self.resolver = resolver
        self._open = opener or getattr(os, "startfile", None)
        self._clip = clipboard or copy_to_clipboard

    def blocked_reason(self, arguments: dict[str, Any]) -> str | None:
        text = str(arguments.get("text") or "")
        if not text.strip():
            return tr("пустое сообщение")
        if len(text) > MAX_TEXT:
            return tr("сообщение длиннее {0} символов", MAX_TEXT)
        try:
            target, error = self.resolver.resolve(str(arguments.get("recipient") or ""))
        except TelegramError as exc:
            return tr("Telegram недоступен: {0}", exc)
        return error or None

    def risk_note(self, arguments: dict[str, Any]) -> str:
        target, error = self.resolver.resolve(str(arguments.get("recipient") or ""))
        if target is None:
            return error
        how = (tr("будет отправлено сразу через ваш аккаунт") if target.via == "telethon"
               else tr("откроется чат в Telegram Desktop, текст будет в буфере обмена — отправите сами"))
        return tr('Кому: {0}\nТекст:\n«{1}»\nСпособ: {2}', _who(target), arguments.get('text', ''), how)

    def confirm_phrase(self, arguments: dict[str, Any]) -> str:
        from assistant.voice.speech_text import to_whom

        target, _ = self.resolver.resolve(str(arguments.get("recipient") or ""))
        who = target.spoken_name if target else str(arguments.get("recipient", ""))
        kind = target.kind if target else "user"
        text = str(arguments.get("text") or "")
        text = text if len(text) <= 200 else text[:197] + "…"
        if target is None or target.via == "telethon":
            return tr("Отправляем {0} в Телеграм: «{1}»?", to_whom(who, kind), text)
        return (tr("Готовлю сообщение {0}: «{1}». Чат откроется в Телеграме, а отправка — вручную. "
                   "Подходит?",
                   to_whom(who, kind), text))

    def execute(self, **kwargs: Any) -> ToolResult:
        recipient = str(kwargs.get("recipient") or "")
        text = str(kwargs.get("text") or "").strip()
        if not text or len(text) > MAX_TEXT:
            return ToolResult.failure(tr("Пустое или слишком длинное сообщение"), tool_name=self.name)
        try:
            target, error = self.resolver.resolve(recipient)
        except TelegramError as exc:
            return ToolResult.failure(str(exc), tool_name=self.name)
        if target is None:
            return ToolResult.failure(error, tool_name=self.name)
        self.resolver.forget(recipient)  # the next message resolves afresh
        if target.peer is not None:
            try:
                reply_to = int(kwargs["reply_to"]) if kwargs.get("reply_to") else None
                msg_id = (self.resolver.service.send(target.peer.id, text, reply_to=reply_to) if reply_to
                          else self.resolver.service.send(target.peer.id, text))
            except Exception as exc:
                return ToolResult.failure(tr("Не отправлено: {0}: {1}", type(exc).__name__, exc), tool_name=self.name)
            return ToolResult.success(data={"sent": True, "to": _who(target), "message_id": msg_id,
                                            **_save_hint(target)}, tool_name=self.name)
        if self._open is None:
            return ToolResult.failure(tr("Открытие tg:// доступно только в Windows"), tool_name=self.name)
        copied = self._clip(text)
        try:
            self._open(tg_link(target))
        except OSError as exc:
            return ToolResult.failure(tr("Telegram Desktop не открылся: {0}", exc), tool_name=self.name)
        note = (tr("Чат открыт, текст в буфере обмена: вставьте его (Ctrl+V) и нажмите Enter.")
                if copied else tr("Чат открыт. Текст для отправки: {0}", text))
        return ToolResult.success(data={"sent": False, "opened_chat": target.display, "copied": copied,
                                        "note": note}, tool_name=self.name)


class TelegramChatsTool(Tool):
    name = "telegram_chats"
    group = "messaging"
    description = "Список чатов Telegram (имя, @username, непрочитанные); query — фильтр по имени."
    permission = ToolPermission.LOW
    timeout = 60.0
    parameters = {"type": "object", "properties": {"query": {"type": "string"},
                                                   "unread_only": {"type": "boolean"}}, "required": []}

    def __init__(self, service: TelegramService) -> None:
        self.service = service

    def execute(self, **kwargs: Any) -> ToolResult:
        if not self.service.ready():
            return ToolResult.failure(_not_ready(self.service), tool_name=self.name)
        try:
            peers = self.service.dialogs(refresh=True)
        except Exception as exc:
            return ToolResult.failure(f"{type(exc).__name__}: {exc}", tool_name=self.name)
        q = str(kwargs.get("query") or "")
        if q:
            peers = match_peers(peers, q)
        if kwargs.get("unread_only"):
            peers = [p for p in peers if p.unread]
        return ToolResult.success(data={"chats": [p.as_dict() for p in peers[:40]]}, tool_name=self.name)


class TelegramReadTool(Tool):
    name = "telegram_read"
    group = "messaging"
    description = ("Прочитать последние сообщения чата Telegram (chat — имя, как в списке чатов, или @username). "
                   "У сообщений есть id (для ответа reply_to и для telegram_play) и пометки медиа. "
                   "Пересказывай своими словами, коротко.")
    permission = ToolPermission.MEDIUM
    timeout = 60.0
    parameters = {"type": "object", "properties": {"chat": {"type": "string"}, "limit": {"type": "integer"}},
                  "required": ["chat"]}

    def __init__(self, resolver: RecipientResolver) -> None:
        self.resolver = resolver

    def blocked_reason(self, arguments: dict[str, Any]) -> str | None:
        if not self.resolver.service.ready():
            return _not_ready(self.resolver.service)
        try:
            target, error = self.resolver.resolve(str(arguments.get("chat") or ""))
        except TelegramError as exc:
            return str(exc)
        return error or None

    def risk_note(self, arguments: dict[str, Any]) -> str:
        target, _ = self.resolver.resolve(str(arguments.get("chat") or ""))
        who = target.display if target else arguments.get("chat")
        return tr('Чат: {0}\nТекст переписки будет передан языковой модели (облачному провайдеру).', who)

    def execute(self, **kwargs: Any) -> ToolResult:
        target, error = self.resolver.resolve(str(kwargs.get("chat") or ""))
        if target is None or target.peer is None:
            return ToolResult.failure(error or tr("Нужен вход в Telegram"), tool_name=self.name)
        limit = max(1, min(int(kwargs.get("limit") or 15), 50))
        try:
            messages = self.resolver.service.read(target.peer.id, limit)
        except Exception as exc:
            return ToolResult.failure(f"{type(exc).__name__}: {exc}", tool_name=self.name)
        return ToolResult.success(data={"chat": target.display, "messages": messages}, tool_name=self.name)


class TelegramUnreadTool(Tool):
    name = "telegram_unread"
    group = "messaging"
    description = ("Что пришло в Telegram: чаты с непрочитанными и последние непрочитанные сообщения "
                   "(текст; голосовые, кружки, видео — с пометкой и id). Перескажи коротко своими словами: "
                   "«Андрей зовёт гулять в семь», а не дословно.")
    permission = ToolPermission.MEDIUM
    timeout = 90.0
    parameters = {"type": "object", "properties": {}, "required": []}

    def __init__(self, service: TelegramService) -> None:
        self.service = service

    def blocked_reason(self, arguments: dict[str, Any]) -> str | None:
        return None if self.service.ready() else _not_ready(self.service)

    def risk_note(self, arguments: dict[str, Any]) -> str:
        return tr("Непрочитанные сообщения будут переданы языковой модели (облачному провайдеру).")

    def execute(self, **kwargs: Any) -> ToolResult:
        try:
            chats = self.service.unread()
        except Exception as exc:
            return ToolResult.failure(f"{type(exc).__name__}: {exc}", tool_name=self.name)
        return ToolResult.success(data={"chats": chats, "nothing_new": not chats}, tool_name=self.name)


PLAY_KINDS = {"voice": ("voice", "audio"), "video": ("video_note", "video"),
              "any": ("voice", "audio", "video_note", "video")}


def _decode_audio(path: str) -> tuple[Any, int]:
    """OGG/Opus, MP3, WAV … -> (mono int16 array, rate)."""
    import numpy as np
    import soundfile as sf

    data, rate = sf.read(path, dtype="int16", always_2d=True)
    return np.asarray(data.mean(axis=1), dtype=np.int16), int(rate)


def _wav_bytes(samples: Any, rate: int) -> bytes:
    import io
    import wave

    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(samples.tobytes())
    return buf.getvalue()


class TelegramPlayTool(Tool):
    name = "telegram_play"
    group = "messaging"
    description = ("Включить голосовое/аудио, кружок или видео из Telegram («включи», «послушаю»). Без chat — "
                   "самое новое входящее из непрочитанных. kind: voice | video | any. Голосовое звучит через "
                   "Jarvis без окон (игру не свернёт); видео и кружок открываются в плеере. "
                   "action=transcribe — расшифровать голосовое и пересказать («что он там сказал?»).")
    permission = ToolPermission.LOW
    timeout = 300.0
    parameters = {"type": "object", "properties": {
        "chat": {"type": "string"}, "message_id": {"type": "integer"},
        "kind": {"type": "string", "enum": list(PLAY_KINDS)},
        "action": {"type": "string", "enum": ["play", "transcribe"]}}, "required": []}

    def __init__(self, resolver: RecipientResolver, opener: Callable[[str], Any] | None = None,
                 folder: Any = None) -> None:
        import tempfile
        from pathlib import Path

        self.resolver = resolver
        self._open = opener or getattr(os, "startfile", None)
        self.folder = Path(folder) if folder else Path(tempfile.gettempdir()) / "jarvis-telegram-media"
        #: set by the app: () -> VoiceChannel (plays audio, has .stt)
        self.channel_factory: Callable[[], Any] | None = None

    def permission_for(self, arguments: dict[str, Any]) -> ToolPermission:
        # a transcript goes to the cloud STT and then to the language model
        return ToolPermission.MEDIUM if arguments.get("action") == "transcribe" else ToolPermission.LOW

    def blocked_reason(self, arguments: dict[str, Any]) -> str | None:
        if not self.resolver.service.ready():
            return _not_ready(self.resolver.service)
        if arguments.get("chat"):
            try:
                target, error = self.resolver.resolve(str(arguments["chat"]))
            except TelegramError as exc:
                return str(exc)
            if target is None:
                return error
        return None

    def execute(self, **kwargs: Any) -> ToolResult:
        kinds = PLAY_KINDS.get(str(kwargs.get("kind") or "any"), PLAY_KINDS["any"])
        peer_id = None
        who = ""
        if kwargs.get("chat"):
            target, error = self.resolver.resolve(str(kwargs["chat"]))
            if target is None or target.peer is None:
                return ToolResult.failure(error or tr("Нужен вход в Telegram"), tool_name=self.name)
            peer_id, who = target.peer.id, _who(target)
        service = self.resolver.service
        try:
            found = service.find_media(peer_id, kinds, int(kwargs["message_id"]) if kwargs.get("message_id") else None)
            if not found or found.get("media") not in PLAY_KINDS["any"]:
                return ToolResult.failure(tr("Не нашёл такого сообщения") + (tr(" в чате {0}", who) if who else ""),
                                          tool_name=self.name)
            path = service.download(found["peer"], found["id"], self.folder)
        except Exception as exc:
            return ToolResult.failure(f"{type(exc).__name__}: {exc}", tool_name=self.name)
        info = {"from": found.get("from"), "date": found.get("date"), "media": found["media"],
                "seconds": found.get("seconds")}
        if kwargs.get("action") == "transcribe":
            return self._transcribe(path, info)
        if found["media"] in ("video", "video_note"):
            if self._open is None:
                return ToolResult.failure(tr("Открыть видео можно только в Windows"), tool_name=self.name)
            self._open(str(path))
            service.mark_listened(found["peer"], found["id"])
            return ToolResult.success(data={**info, "opened": tr("плеер")}, tool_name=self.name)
        channel = self.channel_factory() if self.channel_factory else None
        if channel is None:
            return ToolResult.failure(tr("Звук недоступен"), tool_name=self.name)
        try:
            samples, rate = _decode_audio(str(path))
        except Exception as exc:
            return ToolResult.failure(tr("Не удалось прочитать звук: {0}", exc), tool_name=self.name)
        completed = channel.play_wav(_wav_bytes(samples, rate))
        service.mark_listened(found["peer"], found["id"])
        return ToolResult.success(data={**info, "played": True, "interrupted": not completed}, tool_name=self.name)

    def _transcribe(self, path: Any, info: dict[str, Any]) -> ToolResult:
        import numpy as np

        channel = self.channel_factory() if self.channel_factory else None
        if channel is None:
            return ToolResult.failure(tr("Распознавание недоступно"), tool_name=self.name)
        try:
            samples, rate = _decode_audio(str(path))
            if rate != 16000:  # what the speech recognizers expect
                idx = np.linspace(0, len(samples) - 1, int(len(samples) * 16000 / rate))
                samples, rate = np.interp(idx, np.arange(len(samples)), samples).astype(np.int16), 16000
            result = channel.stt.transcribe(_wav_bytes(samples, rate))
        except Exception as exc:
            return ToolResult.failure(tr("Не удалось расшифровать: {0}", exc), tool_name=self.name)
        text = getattr(result, "text", "") or ""
        if not text:
            return ToolResult.failure(getattr(result, "error", "") or tr("Речь не распознана"), tool_name=self.name)
        return ToolResult.success(data={**info, "transcript": text}, tool_name=self.name)


class VoiceRecorder:
    """Records through the running hands-free loop (it owns the microphone).

    ``loop`` is set by the app when voice activation starts (App.hands_free).
    """

    def __init__(self) -> None:
        self.loop: Any = None

    @property
    def available(self) -> bool:
        return self.loop is not None and bool(getattr(self.loop, "running", False))

    def record(self, **kwargs: Any) -> bytes | None:
        return self.loop.record(**kwargs) if self.available else None

    def transcribe(self, pcm: bytes) -> str:
        try:
            return str(self.loop.transcribe(pcm) or "")
        except Exception as exc:  # the transcript is only for the confirmation
            logger.info("voice note transcript failed: %s", exc)
            return ""


VOICE_WORDS = "голосовое (гс, гска, войс, аудио)"


class TelegramVoiceRecordTool(Tool):
    name = "telegram_voice_record"
    group = "messaging"
    description = (f"Записать голосовое сообщение в Telegram ({VOICE_WORDS}) с микрофона: пользователь "
                   "говорит сам, запись кончается паузой в 3 секунды. Возвращает voice_note_id и расшифровку; "
                   "затем отправь через telegram_send_voice (пользователь подтвердит). recipient — кому.")
    permission = ToolPermission.LOW
    timeout = 240.0
    parameters = {"type": "object", "properties": {"recipient": {"type": "string"}}, "required": ["recipient"]}

    def __init__(self, resolver: RecipientResolver, store: Any, recorder: VoiceRecorder) -> None:
        self.resolver = resolver
        self.store = store
        self.recorder = recorder

    def blocked_reason(self, arguments: dict[str, Any]) -> str | None:
        if not self.resolver.service.ready():
            return tr("голосовые отправляются только через вход в Telegram: ") + _not_ready(self.resolver.service)
        if not self.recorder.available:
            return (tr("микрофон для записи — у голосовой активации, а она выключена. Включите её на странице "
                       "«Голос» (или можно открыть чат через telegram_open_chat и записать в Telegram)"))
        try:
            target, error = self.resolver.resolve(str(arguments.get("recipient") or ""))
        except TelegramError as exc:
            return str(exc)
        return error or None

    def execute(self, **kwargs: Any) -> ToolResult:
        from assistant.voice.voice_note import MIN_SECONDS, SAMPLE_RATE, trim_silence

        recipient = str(kwargs.get("recipient") or "")
        target, error = self.resolver.resolve(recipient)
        if target is None:
            return ToolResult.failure(error, tool_name=self.name)
        pcm = self.recorder.record(prompt=tr("Записываю. В конце просто помолчите пару секунд."))
        if pcm is None:
            return ToolResult.failure(tr("голосовая активация выключена: записать не получилось"), tool_name=self.name)
        pcm = trim_silence(pcm)
        if len(pcm) / 2 / SAMPLE_RATE < MIN_SECONDS:
            return ToolResult.failure(tr("Ничего не записалось: речь не услышана"), tool_name=self.name)
        transcript = self.recorder.transcribe(pcm)
        try:
            note = self.store.add(pcm, transcript, recipient)
        except Exception as exc:
            return ToolResult.failure(tr("Не удалось сохранить запись: {0}: {1}", type(exc).__name__, exc),
                                      tool_name=self.name)
        return ToolResult.success(data={"voice_note_id": note.id, "seconds": note.seconds,
                                        "transcript": transcript, "recipient": _who(target),
                                        "next": "telegram_send_voice(recipient, voice_note_id)"},
                                  tool_name=self.name)


class TelegramSendVoiceTool(Tool):
    name = "telegram_send_voice"
    group = "messaging"
    description = ("Отправить записанное голосовое (voice_note_id из telegram_voice_record) в Telegram. "
                   "Перед отправкой показывается подтверждение с адресатом, длительностью и расшифровкой.")
    permission = ToolPermission.HIGH
    timeout = 150.0
    parameters = {"type": "object", "properties": {"recipient": {"type": "string"},
                                                   "voice_note_id": {"type": "string"}},
                  "required": ["recipient", "voice_note_id"]}

    def __init__(self, resolver: RecipientResolver, store: Any) -> None:
        self.resolver = resolver
        self.store = store

    def blocked_reason(self, arguments: dict[str, Any]) -> str | None:
        if self.store.get(str(arguments.get("voice_note_id") or "")) is None:
            return tr("запись не найдена (или устарела): запишите заново через telegram_voice_record")
        if not self.resolver.service.ready():
            return _not_ready(self.resolver.service)
        try:
            target, error = self.resolver.resolve(str(arguments.get("recipient") or ""))
        except TelegramError as exc:
            return str(exc)
        return error or None

    def risk_note(self, arguments: dict[str, Any]) -> str:
        target, error = self.resolver.resolve(str(arguments.get("recipient") or ""))
        note = self.store.get(str(arguments.get("voice_note_id") or ""))
        if target is None or note is None:
            return error
        return (tr("Кому: {0}\nГолосовое: {1} с\nРасшифровка:\n«{2}»\nСпособ: сразу через ваш аккаунт",
                   _who(target), f'{note.seconds:.0f}', note.transcript or tr("(не распознано)")))

    def confirm_phrase(self, arguments: dict[str, Any]) -> str:
        from assistant.voice.speech_text import to_whom

        target, _ = self.resolver.resolve(str(arguments.get("recipient") or ""))
        note = self.store.get(str(arguments.get("voice_note_id") or ""))
        who = to_whom(target.spoken_name, target.kind) if target else str(arguments.get("recipient", ""))
        seconds = round(note.seconds) if note else 0
        text = (note.transcript if note else "").strip()
        text = text if len(text) <= 120 else text[:117] + "…"
        heard = tr(" Там: «{0}».", text) if text else ""
        return tr("Отправляем {0} голосовое на {1} сек?{2}", who, seconds, heard)

    def execute(self, **kwargs: Any) -> ToolResult:
        note = self.store.get(str(kwargs.get("voice_note_id") or ""))
        if note is None:
            return ToolResult.failure(tr("Запись не найдена"), tool_name=self.name)
        target, error = self.resolver.resolve(str(kwargs.get("recipient") or ""))
        if target is None or target.peer is None:
            return ToolResult.failure(error or tr("Нужен вход в Telegram"), tool_name=self.name)
        try:
            msg_id = self.resolver.service.send_voice(target.peer.id, str(note.path), note.seconds, note.waveform)
        except Exception as exc:
            return ToolResult.failure(tr("Не отправлено: {0}: {1}", type(exc).__name__, exc), tool_name=self.name)
        self.store.discard(note.id)
        return ToolResult.success(data={"sent": True, "to": _who(target), "seconds": note.seconds,
                                        "message_id": msg_id, **_save_hint(target)}, tool_name=self.name)


_OPEN_NOTES = {
    "chat": "Чат открыт в Telegram Desktop.",
    "call": "Чат открыт: звонок — кнопка с трубкой вверху справа (сам звонок Jarvis не начинает).",
    "video_note": ("Чат открыт: для кружка нажмите на значок микрофона справа внизу — он сменится на камеру — "
                   "и удерживайте его, пока говорите."),
    "voice_note": "Чат открыт: удерживайте значок микрофона справа внизу, пока говорите.",
}


class TelegramOpenChatTool(Tool):
    name = "telegram_open_chat"
    group = "messaging"
    description = ("Открыть чат в Telegram Desktop, чтобы пользователь сам позвонил или записал кружок "
                   "(видеосообщение: «кружок», «кружочек»). purpose: chat | call | video_note | voice_note. "
                   "Голосовое лучше записывать через telegram_voice_record.")
    permission = ToolPermission.LOW
    parameters = {"type": "object", "properties": {
        "recipient": {"type": "string"},
        "purpose": {"type": "string", "enum": list(_OPEN_NOTES)}}, "required": ["recipient"]}

    def __init__(self, resolver: RecipientResolver, opener: Callable[[str], Any] | None = None) -> None:
        self.resolver = resolver
        self._open = opener or getattr(os, "startfile", None)

    def blocked_reason(self, arguments: dict[str, Any]) -> str | None:
        try:
            target, error = self.resolver.resolve(str(arguments.get("recipient") or ""))
        except TelegramError as exc:
            return str(exc)
        if target is not None and not tg_link(target):
            return tr("у чата «{0}» нет ссылки (@username): откройте его в Telegram вручную",
                      target.spoken_name)
        return error or None

    def execute(self, **kwargs: Any) -> ToolResult:
        target, error = self.resolver.resolve(str(kwargs.get("recipient") or ""))
        if target is None:
            return ToolResult.failure(error, tool_name=self.name)
        link = tg_link(target)
        if self._open is None or not link:
            return ToolResult.failure(tr("Не могу открыть этот чат автоматически"), tool_name=self.name)
        try:
            self._open(link)
        except OSError as exc:
            return ToolResult.failure(tr("Telegram Desktop не открылся: {0}", exc), tool_name=self.name)
        purpose = str(kwargs.get("purpose") or "chat")
        return ToolResult.success(data={"opened_chat": _who(target),
                                        "note": tr(_OPEN_NOTES.get(purpose, _OPEN_NOTES["chat"]))},
                                  tool_name=self.name)


def _not_ready(service: TelegramService) -> str:
    status = service.status()
    return {
        "not_installed": tr("не установлен Telethon (pip install telethon)"),
        "not_configured": tr("нет TELEGRAM_API_ID/TELEGRAM_API_HASH в secrets.env"),
        "logged_out": tr("нужно войти в Telegram: Настройки → Telegram"),
    }.get(status, tr("Telegram недоступен ({0})", status))


def register_messaging_tools(registry: Any, session: Any = None, service: TelegramService | None = None) -> None:
    service = service or TelegramService()
    resolver = RecipientResolver(service, session)
    registry.register(TelegramSendTool(resolver))
    registry.register(TelegramChatsTool(service))
    registry.register(TelegramReadTool(resolver))
    from assistant.voice.voice_note import VoiceNoteStore

    store = VoiceNoteStore()
    registry.register(TelegramVoiceRecordTool(resolver, store, VoiceRecorder()))
    registry.register(TelegramSendVoiceTool(resolver, store))
    registry.register(TelegramOpenChatTool(resolver))
    registry.register(TelegramUnreadTool(service))
    registry.register(TelegramPlayTool(resolver))
