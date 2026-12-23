"""Minimal Chrome DevTools Protocol client (stdlib only).

The HTTP endpoints (``/json/list``, ``/json/new`` ...) manage tabs; a tiny
RFC 6455 WebSocket client sends single commands such as
``Runtime.evaluate``. Only loopback addresses are accepted, so the client
can never be pointed at another machine.
"""
from __future__ import annotations

import base64
import json
import os
import socket
import struct
import urllib.parse
import urllib.request
from typing import Any

from assistant.i18n import tr

LOOPBACK = {"127.0.0.1", "localhost", "::1"}


class CDPError(RuntimeError):
    pass


class CDPClient:
    def __init__(self, port: int = 9222, host: str = "127.0.0.1", timeout: float = 5.0) -> None:
        if host not in LOOPBACK:
            raise ValueError("CDP is only allowed on the loopback interface")
        self.host, self.port, self.timeout = host, port, timeout

    # --- HTTP ---------------------------------------------------------------
    def _http(self, path: str, method: str = "GET") -> Any:
        url = f"http://{self.host}:{self.port}{path}"
        req = urllib.request.Request(url, method=method)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # never via a proxy
        try:
            with opener.open(req, timeout=self.timeout) as resp:
                body = resp.read().decode("utf-8", errors="replace")
        except OSError as exc:
            raise CDPError(tr("Chrome DevTools недоступен на порту {0}: {1}", self.port, exc)) from exc
        try:
            return json.loads(body)
        except json.JSONDecodeError:
            return body

    def available(self) -> bool:
        try:
            return isinstance(self._http("/json/version"), dict)
        except CDPError:
            return False

    def tabs(self) -> list[dict[str, Any]]:
        data = self._http("/json/list")
        return [t for t in data if t.get("type") == "page"] if isinstance(data, list) else []

    def new_tab(self, url: str) -> dict[str, Any]:
        data = self._http("/json/new?" + urllib.parse.quote(url, safe=":/?&=%#+@,;"), method="PUT")
        if not isinstance(data, dict):
            raise CDPError(tr("Не удалось открыть вкладку: {0}", data))
        return data

    def activate(self, tab_id: str) -> None:
        self._http(f"/json/activate/{urllib.parse.quote(tab_id)}")

    def close(self, tab_id: str) -> None:
        self._http(f"/json/close/{urllib.parse.quote(tab_id)}")

    # --- WebSocket ----------------------------------------------------------
    def call(self, ws_url: str, method: str, params: dict[str, Any] | None = None,
             timeout: float | None = None) -> dict[str, Any]:
        """Send one CDP command over the tab's WebSocket and return its result."""
        parsed = urllib.parse.urlparse(ws_url)
        if parsed.scheme != "ws" or parsed.hostname not in LOOPBACK:
            raise CDPError(tr("Недопустимый адрес DevTools"))
        with _WebSocket(parsed.hostname, parsed.port or 80, parsed.path, timeout or self.timeout) as ws:
            ws.send(json.dumps({"id": 1, "method": method, "params": params or {}}))
            while True:
                msg = json.loads(ws.recv())
                if msg.get("id") == 1:
                    if "error" in msg:
                        raise CDPError(str(msg["error"].get("message", msg["error"])))
                    return msg.get("result", {})

    def evaluate(self, ws_url: str, expression: str, timeout: float | None = None) -> Any:
        result = self.call(ws_url, "Runtime.evaluate",
                           {"expression": expression, "returnByValue": True}, timeout)
        if result.get("exceptionDetails"):
            raise CDPError(str(result["exceptionDetails"].get("text", "JS error")))
        return result.get("result", {}).get("value")


class _WebSocket:
    def __init__(self, host: str, port: int, path: str, timeout: float) -> None:
        self.sock = socket.create_connection((host, port), timeout=timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        request = (f"GET {path} HTTP/1.1\r\nHost: {host}:{port}\r\nUpgrade: websocket\r\n"
                   f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n")
        self.sock.sendall(request.encode())
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise CDPError("WebSocket handshake failed")
            head += chunk
        status, _, rest = head.partition(b"\r\n\r\n")
        if b" 101 " not in status.split(b"\r\n", 1)[0]:
            raise CDPError("WebSocket handshake rejected: " + status.split(b"\r\n", 1)[0].decode(errors="replace"))
        self._buf = rest

    def __enter__(self) -> _WebSocket:
        return self

    def __exit__(self, *exc: Any) -> None:
        try:
            self._send_frame(0x8, b"")
        except OSError:
            pass
        self.sock.close()

    def _send_frame(self, opcode: int, payload: bytes) -> None:
        header = bytes([0x80 | opcode])
        n = len(payload)
        if n < 126:
            header += bytes([0x80 | n])
        elif n < 65536:
            header += bytes([0x80 | 126]) + struct.pack(">H", n)
        else:
            header += bytes([0x80 | 127]) + struct.pack(">Q", n)
        mask = os.urandom(4)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(header + mask + masked)

    def send(self, text: str) -> None:
        self._send_frame(0x1, text.encode("utf-8"))

    def _read(self, n: int) -> bytes:
        while len(self._buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise CDPError("WebSocket closed")
            self._buf += chunk
        data, self._buf = self._buf[:n], self._buf[n:]
        return data

    def recv(self) -> str:
        parts: list[bytes] = []
        while True:
            b1, b2 = self._read(2)
            opcode, fin = b1 & 0x0F, b1 & 0x80
            n = b2 & 0x7F
            if n == 126:
                n = struct.unpack(">H", self._read(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._read(8))[0]
            mask = self._read(4) if b2 & 0x80 else b""
            payload = self._read(n)
            if mask:
                payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
            if opcode == 0x9:  # ping
                self._send_frame(0xA, payload)
                continue
            if opcode == 0x8:
                raise CDPError("WebSocket closed by Chrome")
            if opcode in (0x1, 0x2, 0x0):
                parts.append(payload)
                if fin:
                    return b"".join(parts).decode("utf-8", errors="replace")
