"""Telegram account access through Telethon (MTProto, the user's own account).

* ``TELEGRAM_API_ID`` / ``TELEGRAM_API_HASH`` come from
  ``~/.config/jarvis/secrets.env`` (create them at https://my.telegram.org);
  they are read, never written or shown.
* The login session lives in ``~/.config/jarvis/telegram.session``. It is
  equivalent to a logged-in device: it never leaves the computer, and the
  terminal tool refuses to touch it.
* Telethon runs on its own asyncio loop in a daemon thread; every public
  method is synchronous and has a timeout, so tools and the GUI can call it
  from worker threads.

Login (phone -> code -> optional 2FA password) is driven by the GUI; the
assistant itself never asks for or sees the code or the password.
"""
from __future__ import annotations

import asyncio
import logging
import re
import threading
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from assistant.i18n import tr

logger = logging.getLogger(__name__)


def session_path() -> Path:
    return Path.home() / ".config" / "jarvis" / "telegram.session"


@dataclass
class Peer:
    id: int
    name: str
    username: str = ""
    kind: str = "user"  # user | group | channel
    unread: int = 0

    def label(self) -> str:
        return f"{self.name} (@{self.username})" if self.username else f"{self.name} [id {self.id}]"

    def as_dict(self) -> dict[str, Any]:
        return {"id": self.id, "name": self.name, "username": self.username, "type": self.kind,
                "unread": self.unread}


class TelegramError(RuntimeError):
    """The text is for the user."""

    plain = True


#: What Telegram answers to a login, in plain words (by the name of Telethon's error).
LOGIN_ERRORS = {
    "ApiIdInvalidError": "Telegram не принял api_id и api_hash. Сверьте обе строки файла с сайтом.",
    "PhoneNumberInvalidError": "Telegram не знает такого номера. Введите его целиком, с + и кодом страны.",
    "PhoneNumberBannedError": "Этот номер заблокирован в Telegram.",
    "PhoneCodeInvalidError": "Код не подошёл. Проверьте его и введите ещё раз.",
    "PhoneCodeExpiredError": "Код устарел. Запросите новый.",
    "PasswordHashInvalidError": "Пароль не подошёл. Введите его ещё раз.",
    "FloodWaitError": "Слишком много попыток. Telegram просит подождать.",
}


def _stem(word: str) -> str:
    """"Андрею"/"Андрея" -> "андре": crude Russian inflection tolerance."""
    w = word.lower().replace("ё", "е")
    return w[:-1] if len(w) > 4 else w


def media_kind(m: Any) -> str:
    """voice | video_note | video | audio | photo | sticker | document | "" (text)."""
    if not getattr(m, "media", None):
        return ""
    if getattr(m, "voice", None):
        return "voice"
    if getattr(m, "video_note", None):
        return "video_note"
    if getattr(m, "gif", None) or getattr(m, "sticker", None):
        return "sticker"
    if getattr(m, "video", None):
        return "video"
    if getattr(m, "audio", None):
        return "audio"
    if getattr(m, "photo", None):
        return "photo"
    return "document"


MEDIA_LABELS = {"voice": "[голосовое]", "video_note": "[кружок]", "video": "[видео]", "audio": "[аудио]",
                "photo": "[фото]", "sticker": "[стикер]", "document": "[файл]"}


async def _message_view(m: Any) -> dict[str, Any]:
    from telethon.utils import get_display_name

    sender = tr("я") if m.out else (get_display_name(await m.get_sender()) if m.sender_id else "")
    kind = media_kind(m)
    view: dict[str, Any] = {"id": int(m.id), "date": m.date.astimezone().strftime("%Y-%m-%d %H:%M"),
                            "from": sender, "text": (m.message or "")[:1000], "media": kind}
    if kind:
        view["text"] = (tr(MEDIA_LABELS.get(kind, "[медиа]")) + " " + view["text"]).strip()
        duration = getattr(getattr(m, "file", None), "duration", None)
        if duration:
            view["seconds"] = int(duration)
    return view


_LAT = {"а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e", "ж": "zh", "з": "z", "и": "i",
        "й": "i", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t",
        "у": "u", "ф": "f", "х": "h", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sch", "ъ": "", "ы": "y", "ь": "",
        "э": "e", "ю": "yu", "я": "ya", "і": "i", "ї": "i", "є": "e"}


def latin_key(text: str) -> str:
    """A spelling-tolerant Latin form: «Саша Бас», "Sasha Bas", "Sania bro" → "sania bro"."""
    s = "".join(_LAT.get(ch, ch) for ch in text.lower())
    s = re.sub(r"[^a-z0-9 ]+", " ", s)
    for a, b in (("kh", "h"), ("ck", "k"), ("ph", "f"), ("w", "v"), ("x", "ks"), ("q", "k"), ("j", "i"),
                 ("y", "i"), ("ee", "i"), ("oo", "u")):
        s = s.replace(a, b)
    s = re.sub(r"(.)\1+", r"\1", s)  # double letters
    return " ".join(s.split())


def _fuzzy_peers(peers: list[Peer], query: str) -> list[Peer]:
    """Names as shown in Telegram, said aloud: «напиши Саше Бас» → "Sasha Bas"."""
    import difflib

    from assistant.voice.speech_text import name_keys

    qwords = [{latin_key(k) for k in name_keys(w)} for w in query.split()]
    scored = []
    for p in peers:
        words = latin_key(p.name).split()
        if not words or not qwords:
            continue
        total = 0.0
        for variants in qwords:
            best = 0.0
            for v in variants:
                for w in words:
                    r = 1.0 if (len(v) >= 3 and w.startswith(v)) else difflib.SequenceMatcher(None, v, w).ratio()
                    best = max(best, r)
            total += best
        score = total / len(qwords)
        if score >= 0.8:
            scored.append((score, p))
    if not scored:
        return []
    top = max(s for s, _ in scored)
    return [p for s, p in scored if s >= top - 0.05]


def match_peers(peers: list[Peer], query: str) -> list[Peer]:
    """Exact (name or @username) matches first; otherwise word-prefix matches."""
    q = query.strip().lower().replace("ё", "е")
    if not q:
        return []
    if q.startswith("@"):
        return [p for p in peers if p.username.lower() == q[1:]]
    exact = [p for p in peers if p.name.lower().replace("ё", "е") == q or p.username.lower() == q]
    if exact:
        return exact
    qwords = [_stem(w) for w in q.split()]
    out = []
    for p in peers:
        words = p.name.lower().replace("ё", "е").split()
        if all(any(w.startswith(qw) for w in words) for qw in qwords):
            out.append(p)
    return out or _fuzzy_peers(peers, query)


class TelegramService:
    def __init__(self, secrets: Any = None, path: Path | None = None) -> None:
        self._secrets = secrets
        self._path = path or session_path()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._client: Any = None
        self._used: tuple[int, str] | None = None
        self._lock = threading.Lock()
        self._phone = ""
        self._code_hash = ""
        self._peers: list[Peer] = []

    # --- configuration --------------------------------------------------------
    def _store(self) -> Any:
        if self._secrets is None:
            from assistant.config.secrets import get_secret_store

            self._secrets = get_secret_store()
        return self._secrets

    def credentials(self) -> tuple[int, str] | None:
        store = self._store()
        api_id = str(store.get("TELEGRAM_API_ID", "")).strip()
        api_hash = str(store.get("TELEGRAM_API_HASH", "")).strip()
        if not api_id.isdigit() or not re.fullmatch(r"[0-9a-fA-F]{32}", api_hash):
            return None
        from assistant.config.secrets import register_secret

        register_secret(api_hash)
        return int(api_id), api_hash

    @staticmethod
    def installed() -> bool:
        try:
            import telethon  # noqa: F401
        except ImportError:
            return False
        return True

    # --- event loop -------------------------------------------------------------
    def _ensure_loop(self) -> asyncio.AbstractEventLoop:
        with self._lock:
            if self._loop is None:
                loop = asyncio.new_event_loop()
                self._thread = threading.Thread(target=loop.run_forever, name="telegram-loop", daemon=True)
                self._thread.start()
                self._loop = loop
            return self._loop

    def _run(self, factory: Callable[[], Awaitable[Any]], timeout: float = 30.0) -> Any:
        loop = self._ensure_loop()
        future = asyncio.run_coroutine_threadsafe(factory(), loop)
        try:
            return future.result(timeout)
        except TimeoutError as exc:
            future.cancel()
            raise TelegramError(tr("Telegram не ответил вовремя")) from exc
        except Exception as exc:
            known = LOGIN_ERRORS.get(type(exc).__name__)
            if known is None:
                raise
            raise TelegramError(tr(known)) from exc

    async def _client_async(self) -> Any:
        creds = self.credentials()
        if self._client is not None and creds is not None and self._used and creds != self._used:
            await self._client.disconnect()  # the values in the file were corrected
            self._client = None
        if self._client is None:
            if creds is None:
                raise TelegramError(tr("Не заданы TELEGRAM_API_ID и TELEGRAM_API_HASH в secrets.env"))
            from telethon import TelegramClient

            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._used = creds
            self._client = TelegramClient(str(self._path), creds[0], creds[1],
                                          device_model="Jarvis desktop assistant", app_version="Jarvis")
        if not self._client.is_connected():
            await self._client.connect()
        return self._client

    # --- status and login ------------------------------------------------------------
    def status(self) -> str:
        """not_installed | not_configured | logged_out | ready | error: <msg>."""
        if not self.installed():
            return "not_installed"
        if self.credentials() is None:
            return "not_configured"
        if not self._path.exists() and self._client is None:
            return "logged_out"
        try:
            async def check() -> bool:
                client = await self._client_async()
                return bool(await client.is_user_authorized())
            return "ready" if self._run(check, 20) else "logged_out"
        except Exception as exc:
            return f"error: {type(exc).__name__}: {exc}"[:200]

    def signed_out(self) -> bool:
        """Was the account never connected? Answered from the files, without the network."""
        return self.installed() and (self.credentials() is None or not self._path.exists())

    def ready(self) -> bool:
        return self.status() == "ready"

    def request_code(self, phone: str) -> None:
        phone = re.sub(r"[^\d+]", "", phone)
        if not re.fullmatch(r"\+?\d{7,15}", phone):
            raise TelegramError(tr("Неверный номер телефона"))

        async def go() -> None:
            client = await self._client_async()
            sent = await client.send_code_request(phone)
            self._phone, self._code_hash = phone, sent.phone_code_hash
        self._run(go, 40)

    def submit_code(self, code: str) -> str:
        """'ready' or 'password_needed'."""
        from telethon.errors import SessionPasswordNeededError

        if not self._code_hash:
            raise TelegramError(tr("Сначала запросите код"))

        async def go() -> str:
            client = await self._client_async()
            try:
                await client.sign_in(phone=self._phone, code=code.strip(), phone_code_hash=self._code_hash)
            except SessionPasswordNeededError:
                return "password_needed"
            return "ready"
        return self._run(go, 40)

    def submit_password(self, password: str) -> None:
        async def go() -> None:
            client = await self._client_async()
            await client.sign_in(password=password)
        self._run(go, 40)

    def logout(self) -> None:
        async def go() -> None:
            client = await self._client_async()
            await client.log_out()
        try:
            self._run(go, 30)
        finally:
            self._client = None
            self._peers = []

    def me(self) -> str:
        async def go() -> str:
            client = await self._client_async()
            user = await client.get_me()
            name = " ".join(filter(None, [user.first_name, user.last_name]))
            return f"{name} (@{user.username})" if user.username else name
        return self._run(go, 20)

    # --- data -------------------------------------------------------------------------
    def dialogs(self, limit: int = 200, refresh: bool = False) -> list[Peer]:
        if self._peers and not refresh:
            return self._peers

        async def go() -> list[Peer]:
            client = await self._client_async()
            out = []
            async for d in client.iter_dialogs(limit=limit):
                kind = "user" if d.is_user else ("channel" if d.is_channel and not d.is_group else "group")
                username = getattr(d.entity, "username", None) or ""
                out.append(Peer(int(d.id), d.name or "", username, kind, int(d.unread_count or 0)))
            return out
        self._peers = self._run(go, 60)
        return self._peers

    def lookup_username(self, username: str) -> Peer | None:
        async def go() -> Peer | None:
            from telethon.utils import get_display_name, get_peer_id

            client = await self._client_async()
            try:
                entity = await client.get_entity(username)
            except (ValueError, TypeError):
                return None
            return Peer(int(get_peer_id(entity)), get_display_name(entity), getattr(entity, "username", "") or "")
        return self._run(go, 20)

    def send(self, peer_id: int, text: str, reply_to: int | None = None) -> int:
        async def go() -> int:
            client = await self._client_async()
            entity = await client.get_input_entity(peer_id)
            msg = (await client.send_message(entity, text, reply_to=reply_to) if reply_to
                   else await client.send_message(entity, text))
            return int(msg.id)
        return self._run(go, 30)

    def unread(self, per_chat: int = 5, max_chats: int = 10) -> list[dict[str, Any]]:
        """Chats with unread messages and their latest unread messages."""
        async def go() -> list[dict[str, Any]]:
            client = await self._client_async()
            out = []
            async for d in client.iter_dialogs(limit=100):
                if not d.unread_count or (d.is_channel and not d.is_group):
                    continue  # channels are news feeds, not "messages for me"
                messages = []
                async for m in client.iter_messages(d.entity, limit=min(per_chat, d.unread_count)):
                    messages.append(await _message_view(m))
                kind = "user" if d.is_user else "group"
                out.append({"chat": d.name or "", "id": int(d.id), "type": kind, "unread": int(d.unread_count),
                            "messages": list(reversed(messages))})
                if len(out) >= max_chats:
                    break
            return out
        return self._run(go, 60)

    def find_media(self, peer_id: int | None, kinds: tuple[str, ...], message_id: int | None = None,
                   incoming_only: bool = True) -> dict[str, Any] | None:
        """The message to play: by id, else the newest matching one (in a chat or in unread chats)."""
        async def go() -> dict[str, Any] | None:
            client = await self._client_async()
            if peer_id is not None and message_id:
                m = await client.get_messages(await client.get_input_entity(peer_id), ids=int(message_id))
                return {"peer": peer_id, **(await _message_view(m))} if m else None
            if peer_id is not None:
                chats = [peer_id]
            else:  # «включи голосовое»: newest one in chats with unread messages, then any recent chat
                chats = []
                async for d in client.iter_dialogs(limit=30):
                    if d.unread_count and not (d.is_channel and not d.is_group):
                        chats.append(int(d.id))
                if not chats:
                    async for d in client.iter_dialogs(limit=10):
                        chats.append(int(d.id))
            best = None
            for chat in chats:
                async for m in client.iter_messages(await client.get_input_entity(chat), limit=40):
                    view = await _message_view(m)
                    if view["media"] in kinds and (not incoming_only or view["from"] != "я"):
                        if best is None or m.date > best[0]:
                            best = (m.date, {"peer": chat, **view})
                        break
            return best[1] if best else None
        return self._run(go, 60)

    def download(self, peer_id: int, message_id: int, folder: Path) -> Path:
        async def go() -> Path:
            client = await self._client_async()
            m = await client.get_messages(await client.get_input_entity(peer_id), ids=int(message_id))
            if m is None or not m.media:
                raise TelegramError(tr("в сообщении нет медиа"))
            folder.mkdir(parents=True, exist_ok=True)
            path = await client.download_media(m, file=str(folder))
            if not path:
                raise TelegramError(tr("не удалось скачать"))
            return Path(path)
        return self._run(go, 180)

    def mark_listened(self, peer_id: int, message_id: int) -> None:
        """Mark read and, for voice/video notes, «listened» (as the app does)."""
        async def go() -> None:
            from telethon import functions

            client = await self._client_async()
            entity = await client.get_input_entity(peer_id)
            await client.send_read_acknowledge(entity, max_id=int(message_id))
            try:
                await client(functions.messages.ReadMessageContentsRequest(id=[int(message_id)]))
            except Exception:  # channels/groups use another call; a read mark is enough
                pass
        try:
            self._run(go, 20)
        except Exception as exc:
            logger.info("mark listened failed: %s", exc)

    def send_voice(self, peer_id: int, path: str, seconds: float, waveform: bytes) -> int:
        """Send an OGG/Opus file as a voice message (with duration and waveform)."""
        async def go() -> int:
            from telethon.tl.types import DocumentAttributeAudio
            from telethon.utils import encode_waveform

            client = await self._client_async()
            entity = await client.get_input_entity(peer_id)
            attr = DocumentAttributeAudio(duration=max(1, round(seconds)), voice=True,
                                          waveform=encode_waveform(waveform))
            msg = await client.send_file(entity, path, voice_note=True, attributes=[attr])
            return int(msg.id)
        return self._run(go, 120)

    def peer_by_id(self, peer_id: int) -> Peer | None:
        return next((p for p in self.dialogs() if p.id == peer_id), None)

    def read(self, peer_id: int, limit: int = 15) -> list[dict[str, Any]]:
        async def go() -> list[dict[str, Any]]:

            client = await self._client_async()
            entity = await client.get_input_entity(peer_id)
            out = []
            async for m in client.iter_messages(entity, limit=limit):
                out.append(await _message_view(m))
            return list(reversed(out))
        return self._run(go, 40)

    def shutdown(self) -> None:
        if self._loop is None:
            return
        if self._client is not None:
            try:
                async def bye() -> None:
                    await self._client.disconnect()
                self._run(bye, 5)
            except Exception:
                pass
        self._loop.call_soon_threadsafe(self._loop.stop)
