# Minimal stdlib HTTP transport shared by every cloud adapter (LLM, STT, TTS).
from __future__ import annotations

import http.client
import json
import socket
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass, field
from typing import Any, Iterator, Sequence

from assistant.llm.base import (
    BadResponse,
    CancellationToken,
    OperationCancelled,
    ProviderUnavailable,
    error_for_status,
)

DEFAULT_TIMEOUT = 120.0
USER_AGENT = "jarvis-assistant/0.2"


@dataclass(frozen=True)
class HttpResult:
    """Body plus response headers (rate-limit headers live there)."""

    body: bytes
    status: int = 200
    headers: dict[str, str] = field(default_factory=dict)
    content_type: str = ""

    def json(self) -> dict[str, Any]:
        return _parse_json_object(self.body)


def _parse_json_object(raw: bytes) -> dict[str, Any]:
    try:
        data = json.loads(raw)
    except (ValueError, UnicodeDecodeError) as exc:
        raise BadResponse(f"invalid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise BadResponse(f"expected JSON object, got {type(data).__name__}")
    return data


def _headers_dict(headers: Any) -> dict[str, str]:
    try:
        return {str(k): str(v) for k, v in headers.items()}
    except Exception:
        return {}


def request(
    url: str,
    *,
    method: str = "GET",
    data: bytes | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = DEFAULT_TIMEOUT,
    cancel: CancellationToken | None = None,
) -> HttpResult:
    """Send one HTTP request and map every failure to a ProviderError.

    With ``cancel`` the connection is closed as soon as the token is
    cancelled, so the server stops generating an answer nobody waits for.
    """
    if cancel is None:
        return _request(url, method, data, headers, timeout, urllib.request.urlopen)
    cancel.check()
    try:
        return _request(url, method, data, headers, timeout, _abortable_opener(cancel).open)
    except Exception as exc:
        if cancel.cancelled:  # our own abort looks like a network error
            raise OperationCancelled("cancelled") from exc
        raise


def _abortable_opener(cancel: CancellationToken) -> urllib.request.OpenerDirector:
    """An opener whose connections are shut down when ``cancel`` fires."""

    def track(base: type) -> Any:
        def connect(host: str, **kwargs: Any) -> Any:
            conn = base(host, **kwargs)
            cancel.on_cancel(lambda: _abort(conn))
            return conn

        return connect

    class Http(urllib.request.HTTPHandler):
        def http_open(self, req: Any) -> Any:
            return self.do_open(track(http.client.HTTPConnection), req)

    class Https(urllib.request.HTTPSHandler):
        def https_open(self, req: Any) -> Any:
            return self.do_open(track(http.client.HTTPSConnection), req, context=self._context)

    return urllib.request.build_opener(Http, Https)


def _abort(conn: Any) -> None:
    sock = getattr(conn, "sock", None)
    if sock is not None:
        try:
            socket.socket.shutdown(sock, socket.SHUT_RDWR)  # wakes the blocked reader
        except OSError:
            pass


def _request(url: str, method: str, data: bytes | None, headers: dict[str, str] | None,
             timeout: float, urlopen: Any) -> HttpResult:
    all_headers = {"User-Agent": USER_AGENT, **(headers or {})}
    req = urllib.request.Request(url, data=data, method=method, headers=all_headers)
    try:
        with urlopen(req, timeout=timeout) as resp:
            body = resp.read()
            hdrs = _headers_dict(resp.headers)
            return HttpResult(
                body=body,
                status=int(getattr(resp, "status", 200) or 200),
                headers=hdrs,
                content_type=hdrs.get("Content-Type", ""),
            )
    except urllib.error.HTTPError as exc:
        try:
            detail = exc.read().decode("utf-8", "replace")[:500]
        except Exception:
            detail = ""
        raise error_for_status(exc.code, detail, _headers_dict(exc.headers)) from exc
    except urllib.error.URLError as exc:
        raise ProviderUnavailable(f"connection failed: {exc.reason}") from exc
    except (TimeoutError, socket.timeout) as exc:
        raise ProviderUnavailable(f"timeout after {timeout:.0f}s") from exc
    except ConnectionError as exc:
        raise ProviderUnavailable(f"connection error: {exc}") from exc


def get_json(
    url: str,
    *,
    timeout: float = DEFAULT_TIMEOUT,
    headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    """GET and parse a JSON object (read-only endpoints such as /models)."""
    return request(url, method="GET", headers=headers, timeout=timeout).json()


def post_json_ex(
    url: str,
    payload: dict[str, Any],
    *,
    timeout: float = DEFAULT_TIMEOUT,
    headers: dict[str, str] | None = None,
    cancel: CancellationToken | None = None,
) -> tuple[dict[str, Any], dict[str, str]]:
    """POST JSON; return the parsed body and the response headers."""
    body = json.dumps(payload).encode("utf-8")
    result = request(
        url,
        method="POST",
        data=body,
        headers={"Content-Type": "application/json", **(headers or {})},
        timeout=timeout,
        cancel=cancel,
    )
    return result.json(), result.headers


def post_json(
    url: str,
    payload: dict[str, Any],
    *,
    timeout: float = DEFAULT_TIMEOUT,
    headers: dict[str, str] | None = None,
    cancel: CancellationToken | None = None,
) -> dict[str, Any]:
    """POST JSON and return the parsed JSON object."""
    data, _ = post_json_ex(url, payload, timeout=timeout, headers=headers, cancel=cancel)
    return data


def post_json_for_bytes(
    url: str,
    payload: dict[str, Any],
    *,
    timeout: float = DEFAULT_TIMEOUT,
    headers: dict[str, str] | None = None,
) -> HttpResult:
    """POST JSON, return raw bytes (audio responses from TTS)."""
    body = json.dumps(payload).encode("utf-8")
    return request(
        url,
        method="POST",
        data=body,
        headers={"Content-Type": "application/json", **(headers or {})},
        timeout=timeout,
    )


def open_json_stream(url: str, payload: dict[str, Any], *, timeout: float = DEFAULT_TIMEOUT,
                     headers: dict[str, str] | None = None) -> Any:
    """POST JSON and return the open response: the body is read piece by piece with :func:`read_piece`."""
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), method="POST", headers={
        "User-Agent": USER_AGENT, "Content-Type": "application/json", **(headers or {})})
    try:
        return urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.HTTPError as exc:
        try:
            detail = exc.read().decode("utf-8", "replace")[:500]
        except Exception:
            detail = ""
        raise error_for_status(exc.code, detail, _headers_dict(exc.headers)) from exc
    except OSError as exc:  # URLError, timeouts and connection errors
        raise ProviderUnavailable(f"connection failed: {exc}") from exc


def read_piece(resp: Any, size: int = 65536) -> bytes:
    """What has arrived so far (at most ``size``); b"" at the end."""
    try:
        return resp.read1(size)
    except (OSError, http.client.HTTPException) as exc:
        raise ProviderUnavailable(f"connection lost: {exc}") from exc


def encode_multipart(
    fields: Sequence[tuple[str, str]],
    files: Sequence[tuple[str, str, bytes, str]],
) -> tuple[bytes, str]:
    """Build a multipart/form-data body.

    ``files`` items are ``(field, filename, data, content_type)``.
    Returns ``(body, content_type_header)``.
    """
    boundary = "jarvis" + uuid.uuid4().hex
    parts: list[bytes] = []
    for name, value in fields:
        parts.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n'
            f"{value}\r\n".encode()
        )
    for name, filename, data, ctype in files:
        parts.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"; '
            f'filename="{filename}"\r\nContent-Type: {ctype}\r\n\r\n'.encode()
            + data
            + b"\r\n"
        )
    parts.append(f"--{boundary}--\r\n".encode())
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def post_multipart(
    url: str,
    fields: Sequence[tuple[str, str]],
    files: Sequence[tuple[str, str, bytes, str]],
    *,
    timeout: float = DEFAULT_TIMEOUT,
    headers: dict[str, str] | None = None,
) -> tuple[dict[str, Any], dict[str, str]]:
    """POST multipart form data (audio uploads); returns JSON and headers."""
    body, ctype = encode_multipart(fields, files)
    result = request(
        url,
        method="POST",
        data=body,
        headers={"Content-Type": ctype, **(headers or {})},
        timeout=timeout,
    )
    return result.json(), result.headers


def post_json_lines(
    url: str,
    payload: dict[str, Any],
    *,
    timeout: float = DEFAULT_TIMEOUT,
    headers: dict[str, str] | None = None,
) -> Iterator[dict[str, Any]]:
    """POST JSON and iterate SSE ``data:`` lines or bare JSON lines."""
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
            **(headers or {}),
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            for raw_line in resp:
                line = raw_line.decode("utf-8", "replace").strip()
                if not line or line.startswith(":"):
                    continue
                if line.startswith("data:"):
                    line = line[5:].strip()
                if not line:
                    continue
                if line == "[DONE]":
                    return
                try:
                    chunk = json.loads(line)
                except ValueError:
                    continue
                if isinstance(chunk, dict):
                    yield chunk
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:500]
        raise error_for_status(exc.code, detail, _headers_dict(exc.headers)) from exc
    except urllib.error.URLError as exc:
        raise ProviderUnavailable(f"connection failed: {exc.reason}") from exc
    except (TimeoutError, socket.timeout) as exc:
        raise ProviderUnavailable(f"timeout after {timeout:.0f}s") from exc
