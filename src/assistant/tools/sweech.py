"""Sweech: the files and clipboard of an Android phone over Wi-Fi.

Sweech is an app for the phone; it serves a small HTTP API there (the one
used by the author's sweech-cli). Nothing is installed on the computer.
Unlike LocalSend, Jarvis can look through folders and take files himself,
while the app's server is switched on.

Login and password, when enabled in the app, are read from ``secrets.env``
(SWEECH_USER, SWEECH_PASSWORD) and never shown.
"""
from __future__ import annotations

import json
import os
import posixpath
import re
import ssl
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from assistant.i18n import tr
from assistant.tools import lan
from assistant.tools.base import Tool, ToolPermission, ToolResult, running_cancel_event

PORT = 4444
RISK = {"connect": ToolPermission.LOW, "info": ToolPermission.SAFE, "list": ToolPermission.SAFE,
        "get": ToolPermission.LOW, "clipboard_get": ToolPermission.LOW, "clipboard_set": ToolPermission.LOW,
        "make_folder": ToolPermission.LOW, "put": ToolPermission.HIGH}
MAX_LISTED = 200
HOW = ("Телефон с Sweech не найден. На Android-телефоне нужно открыть приложение Sweech (Google Play), включить в нём "
       "сервер и быть в той же Wi-Fi сети. Приложение покажет адрес вида http://192.168.0.65:4444 — его можно назвать "
       "мне (connect).")


class SweechError(Exception):
    pass


def check_url(url: str) -> str:
    """``http(s)://<private address>:port`` or an error: the phone is always in the home network."""
    url = url.strip().rstrip("/")
    if "://" not in url:
        url = "http://" + url
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https") or not lan.is_private(parts.hostname or ""):
        raise SweechError(tr("Адрес должен быть из домашней сети, например http://192.168.0.65:4444"))
    return f"{parts.scheme}://{parts.hostname}:{parts.port or PORT}"


class Client:
    def __init__(self, url: str, user: str = "", password: str = "", timeout: float = 20.0) -> None:
        self.url, self.timeout = url, timeout
        passwords = urllib.request.HTTPPasswordMgrWithDefaultRealm()
        if user:
            passwords.add_password(None, url, user, password)
        context = ssl.create_default_context()
        context.check_hostname = False  # the phone signs its own certificate
        context.verify_mode = ssl.CERT_NONE
        self._opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=context),
            urllib.request.HTTPDigestAuthHandler(passwords))

    def open(self, path: str, data: Any = None, headers: dict[str, str] | None = None) -> Any:
        req = urllib.request.Request(self.url + urllib.parse.quote(path), data=data, headers=headers or {})
        try:
            return self._opener.open(req, timeout=self.timeout)
        except urllib.error.HTTPError as exc:
            if exc.code == 401:
                raise SweechError(tr("Sweech просит логин и пароль: добавь SWEECH_USER и SWEECH_PASSWORD в "
                                     "secrets.env и перезапусти Jarvis")) from exc
            raise SweechError(tr("телефон ответил кодом {0} на {1}", exc.code, path)) from exc
        except (OSError, ValueError) as exc:
            raise SweechError(tr("нет связи с телефоном: {0}", getattr(exc, 'reason', exc))) from exc

    def json(self, path: str, body: Any = None) -> Any:
        data = json.dumps(body).encode() if body is not None else None
        with self.open(path, data) as resp:
            raw = resp.read(8 << 20)
        if body is not None and not raw.strip():
            return {}
        try:
            return json.loads(raw)
        except ValueError:
            if body is not None:
                return {}
            raise SweechError(tr("это не Sweech: непонятный ответ")) from None


def probe(host: str) -> str | None:
    url = f"http://{host}:{PORT}"
    try:
        info = Client(url, timeout=3.0).json("/api/info")
    except SweechError as exc:
        return url if "SWEECH_USER" in str(exc) else None  # a login is asked: it is there
    return url if isinstance(info, dict) and "storagePaths" in info else None


def safe_name(name: str) -> str:
    """A file name from the phone as a plain Windows file name (never a path)."""
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", posixpath.basename(name.replace("\\", "/"))).rstrip(". ")
    if not name or re.fullmatch(r"(?i)(con|prn|aux|nul|com\d|lpt\d)(\..*)?", name):
        name = f"_{name or 'file'}"
    return name


def free_path(folder: Path, name: str) -> Path:
    target, n = folder / name, 1
    while target.exists():
        target = folder / f"{Path(name).stem} ({n}){Path(name).suffix}"
        n += 1
    return target


class SweechTool(Tool):
    name = "sweech"
    group = "phone"
    description = ("Файлы и буфер обмена Android-телефона с приложением Sweech: list — папка телефона (path; пусто — "
                   "главная память), get — скачать файл с телефона (path) в folder (по умолчанию «Загрузки»), put — "
                   "положить файл компьютера (file) в папку телефона (path), make_folder, clipboard_get / "
                   "clipboard_set (text) — буфер обмена телефона, info — телефон и свободное место, connect — "
                   "запомнить адрес из приложения (url; без него ищет сам).")
    permission = ToolPermission.HIGH
    timeout = 1800.0
    parameters = {"type": "object", "properties": {
        "action": {"type": "string", "enum": list(RISK)}, "path": {"type": "string"}, "file": {"type": "string"},
        "folder": {"type": "string"}, "text": {"type": "string"}, "url": {"type": "string"}},
        "required": ["action"]}

    def __init__(self, book: lan.DeviceBook | None = None, client: Any = Client, finder: Any = None) -> None:
        self._book = book
        self._client = client
        self._find = finder or (lambda: lan.scan(PORT, probe))

    @property
    def book(self) -> lan.DeviceBook:
        if self._book is None:
            self._book = lan.DeviceBook()
        return self._book

    def permission_for(self, arguments: dict[str, Any]) -> ToolPermission:
        return RISK.get(str(arguments.get("action")), ToolPermission.HIGH)

    def risk_note(self, arguments: dict[str, Any]) -> str:
        if arguments.get("action") == "put":
            return tr("Файл {0} будет записан на телефон, в {1}.",
                      arguments.get('file'), arguments.get('path') or 'Download')
        return ""

    def confirm_phrase(self, arguments: dict[str, Any]) -> str:
        return tr("Копирую {0} на телефон. Да?", Path(str(arguments.get('file') or '')).name)

    def _login(self) -> tuple[str, str]:
        from assistant.config.secrets import get_secret_store, register_secret

        store = get_secret_store()
        password = store.get("SWEECH_PASSWORD")
        if password:
            register_secret(password)  # masked in logs
        return store.get("SWEECH_USER"), password

    def _phone(self) -> Any:
        """The remembered phone if it answers, else a search."""
        user, password = self._login()
        for saved in self.book.load("sweech"):
            try:
                url = check_url(str(saved.get("url")))
                host = urllib.parse.urlsplit(url)
                if lan.port_open(host.hostname or "", host.port or PORT, 1.5):
                    return self._client(url, user, password)
            except SweechError:
                continue
        found = self._find()
        if not found:
            raise SweechError(tr(HOW))
        if len(found) > 1:
            raise SweechError(tr("В сети несколько телефонов с Sweech: {0}. Спроси, какой нужен, и "
                                 "вызови connect с его адресом.",
                                 ', '.join(found)))
        self.book.save("sweech", [{"url": found[0]}])
        return self._client(found[0], user, password)

    def execute(self, **kwargs: Any) -> ToolResult:
        try:
            return ToolResult.success(self._run(str(kwargs.get("action") or ""), kwargs), tool_name=self.name)
        except SweechError as exc:
            return ToolResult.failure(str(exc), tool_name=self.name)
        except OSError as exc:
            return ToolResult.failure(f"{type(exc).__name__}: {exc}", tool_name=self.name)

    def _run(self, action: str, args: dict[str, Any]) -> Any:
        if action == "connect" and args.get("url"):
            url = check_url(str(args["url"]))
            info = self._client(url, *self._login()).json("/api/info")
            self.book.save("sweech", [{"url": url}])
            return {"connected": f"{info.get('brand', '')} {info.get('model', '')}".strip() or url}
        phone = self._phone()
        if action in ("info", "connect"):
            info = phone.json("/api/info")
            storage = (info.get("storagePaths") or {}).get("internal") or {}
            return {"phone": f"{info.get('brand', '')} {info.get('model', '')}".strip(),
                    "free": lan.human_size(storage.get("availableBytes") or 0),
                    "total": lan.human_size(storage.get("totalBytes") or 0),
                    "folders": {k: v.get("path") for k, v in (info.get("directories") or {}).items()
                                if isinstance(v, dict) and v.get("exists")}}
        if action == "clipboard_get":
            return {"clipboard": str(phone.json("/api/clipboard").get("content") or "")[:4000]}
        if action == "clipboard_set":
            phone.json("/api/clipboard", {"content": str(args.get("text") or "")})
            return {"copied_to_phone": True}
        path = self._remote(phone, str(args.get("path") or ""), action)
        if action == "list":
            return self._list(phone, path)
        if action == "make_folder":
            phone.json("/api/fileops/mkdir", {"dir": path})
            return {"created": path}
        if action == "get":
            return self._get(phone, path, str(args.get("folder") or ""))
        if action == "put":
            return self._put(phone, path, str(args.get("file") or ""))
        raise SweechError(tr("Неизвестное действие {0}", action))

    @staticmethod
    def _remote(phone: Any, path: str, action: str) -> str:
        """Absolute path on the phone; short names are relative to the main storage."""
        if path.startswith("/"):
            return posixpath.normpath(path)
        info = phone.json("/api/info")
        root = str(((info.get("storagePaths") or {}).get("internal") or {}).get("path") or "/storage/emulated/0")
        if not path and action == "put":
            path = "Download"
        return posixpath.normpath(posixpath.join(root, path))

    @staticmethod
    def _list(phone: Any, path: str) -> dict[str, Any]:
        found = phone.json("/api/ls" + path)
        items = found.get("content") if found.get("isDir") else [found]
        rows = [{"name": i.get("name"), "folder": True} if i.get("isDir") else
                {"name": i.get("name"), "size": lan.human_size(i.get("size") or 0)} for i in items or []]
        return {"path": path, "items": rows[:MAX_LISTED], "total": len(rows)}

    @staticmethod
    def _get(phone: Any, path: str, folder: str) -> dict[str, Any]:
        info = phone.json("/api/ls" + path)
        if info.get("isDir"):
            raise SweechError(tr("Это папка: выбери в ней файлы (list) и скачай их по одному"))
        target_dir = Path(os.path.expandvars(os.path.expanduser(folder))) if folder else downloads()
        if not target_dir.is_dir():
            raise SweechError(tr("Папка не найдена: {0}", target_dir))
        target = free_path(target_dir, safe_name(posixpath.basename(path)))
        part = target.with_name(target.name + ".part")
        cancel, size = running_cancel_event(), 0
        try:
            with phone.open("/api/fs" + path) as resp, part.open("xb") as out:
                while chunk := resp.read(256 * 1024):
                    if cancel is not None and cancel.is_set():
                        raise SweechError(tr("остановлено"))
                    out.write(chunk)
                    size += len(chunk)
            part.rename(target)
        finally:
            part.unlink(missing_ok=True)
        return {"saved": str(target), "size": lan.human_size(size)}

    @staticmethod
    def _put(phone: Any, folder: str, file: str) -> dict[str, Any]:
        files, problem = lan.local_files(file or None)
        if problem or not files:
            raise SweechError(problem or tr("Нужен file — путь к файлу на компьютере"))
        source = files[0]
        listing = phone.json("/api/ls" + folder)
        if not listing.get("isDir"):
            raise SweechError(tr("{0} на телефоне — не папка", folder))
        if any(i.get("name") == source.name for i in listing.get("content") or []):
            raise SweechError(tr("На телефоне в {0} уже есть {1}; ничего не перезаписано", folder, source.name))
        with source.open("rb") as fh:
            phone.open(f"/api/fs{folder}/{source.name}", fh,
                       {"Content-Length": str(source.stat().st_size),
                        "Content-Type": "application/octet-stream"}).close()
        return {"saved_on_phone": f"{folder}/{source.name}"}


def downloads() -> Path:
    from assistant.app import known_folders

    path = Path(known_folders().get("Загрузки") or Path.home() / "Downloads")
    return path if path.is_dir() else Path.home()


def register_sweech_tools(registry: Any, session: Any = None) -> None:
    registry.register(SweechTool())
