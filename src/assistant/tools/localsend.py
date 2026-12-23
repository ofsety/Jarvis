"""LocalSend: files and text to a phone or another computer over Wi-Fi.

Jarvis speaks the open protocol itself (github.com/localsend/protocol, v2),
so sending needs no window. The other device shows its usual question and
decides whether to accept. Receiving is done by the LocalSend app, which
Jarvis can start.

Devices are found with the protocol's HTTP mode (outgoing requests only).
Devices use self-signed certificates; the certificate hash is the device's
fingerprint. It is remembered with the name, and a known name that shows up
with another fingerprint is reported instead of silently trusted. Current
versions also drop callers that show no certificate of their own (checked
with 1.19.1; the protocol text does not say so), so Jarvis has one too.
"""
from __future__ import annotations

import hashlib
import http.client
import json
import mimetypes
import os
import re
import socket
import ssl
import threading
import urllib.parse
from pathlib import Path
from typing import Any, Callable

from assistant.i18n import tr
from assistant.tools import _proc, lan
from assistant.tools.base import Tool, ToolPermission, ToolResult, running_cancel_event

PORT = 53317
API = "/api/localsend/v2/"
#: The person at the other device needs time to press «Принять».
ACCEPT_TIMEOUT = 90.0
CHUNK = 256 * 1024
APP_CANDIDATES = (r"%LOCALAPPDATA%\Programs\LocalSend\localsend_app.exe", r"%ProgramFiles%\LocalSend\localsend_app.exe")
ERRORS = {401: "устройство требует PIN-код LocalSend (или он неверный)", 403: "на устройстве отклонили передачу",
          409: "устройство занято другой передачей", 429: "устройство просит подождать (слишком много запросов)"}


class Refused(Exception):
    """The other device said no; the text says why."""


def app_path() -> str | None:
    return _proc.find_program("localsend_app", APP_CANDIDATES)


class Identity:
    """Jarvis' own self-signed certificate: ``~/.config/jarvis/localsend.pem``."""

    def __init__(self, path: Path | None = None) -> None:
        self._path = path
        self._lock = threading.Lock()
        self._ready: tuple[Path, str] | None = None

    def get(self) -> tuple[Path, str]:
        """``(PEM file with key and certificate, fingerprint)``; made on first use."""
        with self._lock:
            if self._ready is None:
                path = self._path
                if path is None:
                    from assistant.config.providers import user_config_path

                    path = user_config_path().with_name("localsend.pem")
                try:
                    self._ready = path, _fingerprint_of(path)
                except (OSError, ValueError):
                    _make_certificate(path)
                    self._ready = path, _fingerprint_of(path)
            return self._ready


def _fingerprint_of(path: Path) -> str:
    text = path.read_text(encoding="ascii")
    start = text.index("-----BEGIN CERTIFICATE-----")
    return hashlib.sha256(ssl.PEM_cert_to_DER_cert(text[start:])).hexdigest().upper()


def _make_certificate(path: Path) -> None:
    from datetime import datetime, timedelta, timezone

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "LocalSend User")])
    now = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(days=1))
            .not_valid_after(now + timedelta(days=3650)).sign(key, hashes.SHA256()))
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption()) + cert.public_bytes(serialization.Encoding.PEM)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(pem)


IDENTITY = Identity()


def _me() -> dict[str, Any]:
    return {"alias": f"Jarvis ({socket.gethostname()})", "version": "2.1", "deviceModel": "Windows",
            "deviceType": "desktop", "fingerprint": IDENTITY.get()[1], "port": PORT, "protocol": "https",
            "download": False}


def _connect(host: str, port: int, protocol: str, timeout: float) -> tuple[http.client.HTTPConnection, str]:
    """An open connection and the certificate hash ("" for plain http)."""
    if protocol != "https":
        conn = http.client.HTTPConnection(host, port, timeout=timeout)
        conn.connect()
        return conn, ""
    context = ssl.create_default_context()
    context.check_hostname = False  # self-signed by design: the hash is compared instead
    context.verify_mode = ssl.CERT_NONE
    context.load_cert_chain(IDENTITY.get()[0])
    secure = http.client.HTTPSConnection(host, port, timeout=timeout, context=context)
    secure.connect()
    cert = secure.sock.getpeercert(binary_form=True) or b""
    return secure, hashlib.sha256(cert).hexdigest().upper()


def _post(conn: http.client.HTTPConnection, path: str, body: Any = None) -> tuple[int, bytes]:
    data = json.dumps(body).encode() if body is not None else b""
    conn.request("POST", API + path, body=data, headers={"Content-Type": "application/json"})
    resp = conn.getresponse()
    return resp.status, resp.read(1 << 20)


def probe(host: str, port: int = PORT) -> dict[str, Any] | None:
    """Who answers at this address (None = not LocalSend)."""
    for protocol in ("https", "http"):
        try:
            conn, cert = _connect(host, port, protocol, 2.5)
        except (OSError, ssl.SSLError):
            continue
        try:
            status, raw = _post(conn, "register", _me())
            info = json.loads(raw) if status == 200 else None
        except (OSError, ValueError, http.client.HTTPException):
            continue
        finally:
            conn.close()
        if isinstance(info, dict) and info.get("alias"):
            return {"name": str(info["alias"])[:80], "model": str(info.get("deviceModel") or "")[:60],
                    "type": str(info.get("deviceType") or ""), "host": host, "port": port, "protocol": protocol,
                    "fingerprint": cert or str(info.get("fingerprint") or "")}
    return None


def send(device: dict[str, Any], files: list[Path], text: str = "", pin: str = "",
         cancel: threading.Event | None = None) -> dict[str, Any]:
    """Offer the files (or a text message) and transfer what was accepted."""
    entries: dict[str, dict[str, Any]] = {}
    sources: dict[str, Path] = {}
    for i, path in enumerate(files):
        entries[f"f{i}"] = {"id": f"f{i}", "fileName": path.name, "size": path.stat().st_size,
                            "fileType": mimetypes.guess_type(path.name)[0] or "application/octet-stream"}
        sources[f"f{i}"] = path
    if text:
        entries["text"] = {"id": "text", "fileName": "message.txt", "size": len(text.encode()),
                           "fileType": "text/plain", "preview": text}
    host, port, protocol = device["host"], int(device["port"]), device["protocol"]

    def connect(timeout: float) -> http.client.HTTPConnection:
        conn, cert = _connect(host, port, protocol, timeout)
        if cert and device.get("fingerprint") and cert != device["fingerprint"]:
            conn.close()
            raise Refused(tr("по этому адресу отвечает другое устройство (сменился сертификат)"))
        return conn

    conn = connect(ACCEPT_TIMEOUT)
    done = threading.Event()
    if cancel is not None:
        threading.Thread(target=_abort_on, args=(cancel, done, conn), daemon=True).start()
    session = ""
    try:
        query = f"?pin={urllib.parse.quote(pin)}" if pin else ""
        status, raw = _post(conn, "prepare-upload" + query, {"info": _me(), "files": entries})
        if status == 204:  # a text message is delivered with the question itself
            return {"sent": list(entries), "skipped": []}
        if status != 200:
            raise Refused(tr(ERRORS[status]) if status in ERRORS else tr("устройство ответило кодом {0}", status))
        reply = json.loads(raw)
        session, tokens = str(reply["sessionId"]), dict(reply["files"])
        sent = []
        for file_id, token in tokens.items():
            if file_id not in entries:
                continue
            where = urllib.parse.urlencode({"sessionId": session, "fileId": file_id, "token": token})
            up = connect(60.0)
            try:
                _upload(up, where, sources.get(file_id), text, cancel)
            finally:
                up.close()
            sent.append(file_id)
        return {"sent": sent, "skipped": [i for i in entries if i not in sent]}
    except Exception:
        if session:
            _cancel_session(connect, session)
        raise
    finally:
        done.set()
        conn.close()


def _upload(conn: http.client.HTTPConnection, where: str, path: Path | None, text: str,
            cancel: threading.Event | None) -> None:
    size = path.stat().st_size if path is not None else len(text.encode())
    conn.putrequest("POST", f"{API}upload?{where}")
    conn.putheader("Content-Type", "application/octet-stream")
    conn.putheader("Content-Length", str(size))
    conn.endheaders()
    if path is None:
        conn.send(text.encode())
    else:
        with path.open("rb") as fh:
            while chunk := fh.read(CHUNK):
                if cancel is not None and cancel.is_set():
                    raise Refused(tr("остановлено"))
                conn.send(chunk)
    resp = conn.getresponse()
    resp.read(4096)
    if resp.status != 200:
        raise Refused(tr("передача прервана (код {0})", resp.status))


def _abort_on(cancel: threading.Event, done: threading.Event, conn: http.client.HTTPConnection) -> None:
    while not done.wait(0.1):
        if cancel.is_set():
            sock = conn.sock
            if sock is not None:
                try:
                    socket.socket.shutdown(sock, socket.SHUT_RDWR)  # wakes the wait for «Принять»
                except OSError:
                    pass
            return


def _cancel_session(connect: Callable[[float], http.client.HTTPConnection], session: str) -> None:
    try:
        conn = connect(3.0)
        _post(conn, "cancel?" + urllib.parse.urlencode({"sessionId": session}))
        conn.close()
    except Exception:
        pass  # the device drops the session by itself


def _norm(text: str) -> str:
    return re.sub(r"[^\w]+", " ", text.lower().replace("ё", "е")).strip()


_PHONE_WORDS = ("телефон", "мобил", "смартфон", "phone", "айфон", "андроид")


def pick(devices: list[dict[str, Any]], name: str) -> list[dict[str, Any]]:
    """Devices the user may mean; several = ask, never guess."""
    want = _norm(name)
    if not want:
        return devices
    if any(want.startswith(w) or w in want for w in _PHONE_WORDS):
        phones = [d for d in devices if d.get("type") == "mobile"]
        if phones:
            named = [d for d in phones if want in _norm(f"{d['name']} {d['model']}")]
            return named or phones
    exact = [d for d in devices if _norm(d["name"]) == want]
    return exact or [d for d in devices if want in _norm(f"{d['name']} {d['model']}")]


class Finder:
    def __init__(self, book: lan.DeviceBook | None = None,
                 scan: Callable[[], list[dict[str, Any]]] | None = None,
                 check: Callable[[str, int], dict[str, Any] | None] = probe) -> None:
        self._book = book
        self._scan = scan or (lambda: lan.scan(PORT, probe))
        self._check = check

    @property
    def book(self) -> lan.DeviceBook:
        if self._book is None:
            self._book = lan.DeviceBook()
        return self._book

    def find(self) -> list[dict[str, Any]]:
        """Everyone around now; fingerprints are compared with the remembered ones."""
        found = self._scan()
        known = {d.get("name"): d for d in self.book.load("localsend")}
        for device in found:
            old = known.get(device["name"])
            if old and device["protocol"] == "https" and old.get("fingerprint") != device["fingerprint"]:
                device["changed"] = True
            else:
                known[device["name"]] = {k: v for k, v in device.items() if k != "changed"}
        if found:
            self.book.save("localsend", list(known.values()))
        return found

    def locate(self, name: str) -> list[dict[str, Any]]:
        """The named device: the remembered address first (instant), then a search."""
        known = pick(self.book.load("localsend"), name) if name else []
        if len(known) == 1 and lan.is_private(str(known[0].get("host"))):
            now = self._check(known[0]["host"], int(known[0]["port"]))
            if now is not None and now["fingerprint"] == known[0].get("fingerprint"):
                return [now]
        return pick(self.find(), name)


class DevicesTool(Tool):
    name = "localsend_devices"
    group = "phone"
    description = ("Найти телефоны и компьютеры с открытым LocalSend в этой Wi-Fi сети. Для отправки не нужен: "
                   "localsend_send ищет сам.")
    permission = ToolPermission.SAFE
    has_side_effects = False
    timeout = 40.0
    parameters = {"type": "object", "properties": {}, "required": []}

    def __init__(self, finder: Finder | None = None) -> None:
        self.finder = finder or Finder()

    def execute(self, **kwargs: Any) -> ToolResult:
        found = self.finder.find()
        data: dict[str, Any] = {"devices": [{k: d[k] for k in ("name", "model", "type")} for d in found]}
        if not found:
            data["note"] = tr(NOBODY)
        return ToolResult.success(data, tool_name=self.name)


NOBODY = ("Никого не видно. На телефоне должно быть установлено и открыто на экране приложение LocalSend "
          "(localsend.org, бесплатно), и он должен быть в той же Wi-Fi сети; в гостевой сети устройства друг друга "
          "не видят.")


class SendTool(Tool):
    name = "localsend_send"
    group = "phone"
    description = ("Отправить файлы и/или текст на телефон или другой компьютер по Wi-Fi через LocalSend: device — "
                   "«телефон» или имя устройства, files — полные пути, text — сообщение или ссылка. На устройстве "
                   "нужно нажать «Принять». Если устройств несколько — спроси, на какое.")
    permission = ToolPermission.HIGH
    timeout = 1800.0
    parameters = {"type": "object", "properties": {
        "device": {"type": "string"}, "files": {"type": "array", "items": {"type": "string"}},
        "text": {"type": "string"}, "pin": {"type": "string", "description": "если устройство просит PIN"}},
        "required": ["device"]}

    def __init__(self, finder: Finder | None = None, sender: Callable[..., dict[str, Any]] = send) -> None:
        self.finder = finder or Finder()
        self._send = sender

    def risk_note(self, arguments: dict[str, Any]) -> str:
        files, problem = lan.local_files(arguments.get("files"))
        parts = [tr("Устройство: {0}", arguments.get('device'))]
        parts += [problem] if problem else [f"{p.name} ({lan.human_size(p.stat().st_size)})" for p in files]
        if arguments.get("text"):
            parts.append(tr("Текст: {0}", str(arguments['text'])[:300]))
        return "\n".join(parts)

    def confirm_phrase(self, arguments: dict[str, Any]) -> str:
        files, _problem = lan.local_files(arguments.get("files"))
        what = files[0].name if len(files) == 1 else tr("файлов: {0}", len(files)) if files else tr("текст")
        return tr("Отправляю {0} на устройство «{1}». Да?", what, arguments.get('device'))

    def execute(self, **kwargs: Any) -> ToolResult:
        files, problem = lan.local_files(kwargs.get("files"))
        text = str(kwargs.get("text") or "").strip()
        if problem or not (files or text):
            return ToolResult.failure(problem or tr("Нечего отправлять: нужны files или text"), tool_name=self.name)
        found = self.finder.locate(str(kwargs.get("device") or ""))
        if not found:
            return ToolResult.failure(tr(NOBODY), tool_name=self.name)
        if len(found) > 1:
            names = ", ".join(f"«{d['name']}»" for d in found)
            return ToolResult.failure(tr("Подходит несколько устройств: {0}. Спроси, какое нужно.", names),
                                      tool_name=self.name)
        device = found[0]
        if device.get("changed"):
            return ToolResult.failure(
                tr("Устройство называется «{0}», но это не то, что было раньше (другой сертификат). "
                   "Ничего не отправлено. Если LocalSend на нём переустановили — localsend_app(forget).",
                   device['name']),
                tool_name=self.name)
        try:
            result = self._send(device, files, text, str(kwargs.get("pin") or ""), running_cancel_event())
        except Refused as exc:
            return ToolResult.failure(tr("Не отправлено: {0}", exc), tool_name=self.name)
        except TimeoutError:
            return ToolResult.failure(tr("Не отправлено: на устройстве не нажали «Принять»"), tool_name=self.name)
        except (OSError, ValueError, KeyError, http.client.HTTPException) as exc:
            return ToolResult.failure(tr("Передача не удалась: {0}: {1}", type(exc).__name__, exc), tool_name=self.name)
        if not result["sent"]:
            return ToolResult.failure(tr("На устройстве не приняли ни одного файла"), tool_name=self.name)
        return ToolResult.success({"device": device["name"], "sent": len(result["sent"]),
                                   "not_accepted": len(result["skipped"])}, tool_name=self.name)


class AppTool(Tool):
    name = "localsend_app"
    group = "phone"
    description = ("LocalSend на этом компьютере: open — открыть, чтобы принять файлы с телефона (компьютер виден, "
                   "пока приложение запущено); forget — забыть запомненные устройства.")
    permission = ToolPermission.LOW
    parameters = {"type": "object", "properties": {"action": {"type": "string", "enum": ["open", "forget"]}},
                  "required": ["action"]}

    def __init__(self, finder: Finder | None = None, spawner: Callable[..., int] | None = None) -> None:
        self.finder = finder or Finder()
        self._spawn = spawner or _proc.spawn

    def execute(self, **kwargs: Any) -> ToolResult:
        if kwargs.get("action") == "forget":
            self.finder.book.save("localsend", [])
            return ToolResult.success({"forgotten": True}, tool_name=self.name)
        exe = app_path()
        if exe is None:
            return ToolResult.failure(tr("LocalSend не установлен (winget install LocalSend.LocalSend)"),
                                      tool_name=self.name)
        self._spawn([exe], cwd=os.path.dirname(exe))
        return ToolResult.success({"opened": True, "note": tr("На телефоне: LocalSend → Отправить → выбрать этот "
                                      "компьютер. Файлы сохраняются в «Загрузки».")}, tool_name=self.name)


def register_localsend_tools(registry: Any, session: Any = None) -> None:
    finder = Finder()
    registry.register(DevicesTool(finder))
    registry.register(SendTool(finder))
    registry.register(AppTool(finder))
