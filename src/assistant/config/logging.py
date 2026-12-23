"""Structured logging: console text + rotating JSON Lines; secrets redacted."""
from __future__ import annotations

import json
import logging
import re
import sys
from datetime import UTC, datetime
from logging.handlers import RotatingFileHandler

from assistant.config.settings import Settings

logger = logging.getLogger(__name__)

_MARK = "_assistant_handler"
_REDACTED = "[REDACTED]"

_PATTERNS = (
    re.compile(r"\bsk-[A-Za-z0-9][A-Za-z0-9_-]{7,}"),
    # Groq, NVIDIA and OpenRouter key shapes.
    re.compile(r"\bgsk_[A-Za-z0-9]{8,}"),
    re.compile(r"\bnvapi-[A-Za-z0-9_-]{8,}"),
    re.compile(r"\bsk_car_[A-Za-z0-9_-]{8,}"),
    # KEY=value assignments; keeps the key name visible.
    re.compile(
        r"(?i)(?<![A-Z0-9])"
        r"(api[\s_-]?key|token|secret|password)"
        r"(?![A-Z0-9])"
        r"[^\S\n]*[:=][^\S\n]*\S+"
    ),
    re.compile(r"\bbearer\s+[A-Za-z0-9._-]{8,}", re.IGNORECASE),
)


def redact(text: str) -> str:
    out = text
    # Exact values discovered by the secret store, whatever their shape.
    try:
        from assistant.config.secrets import registered_secrets

        for secret in registered_secrets():
            if secret in out:
                out = out.replace(secret, _REDACTED)
    except Exception:
        pass
    def _sub(m: re.Match[str]) -> str:
        name = next((g for g in m.groups() if g), "")
        return f"{name}: {_REDACTED}" if name else _REDACTED
    for pat in _PATTERNS:
        out = pat.sub(_sub, out)
    return out

class RedactingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            record.msg = redact(record.getMessage())
        except Exception:
            pass
        record.args = None
        return True

class JsonFormat(logging.Formatter):
    def format(self, rec: logging.LogRecord) -> str:
        ts = datetime.fromtimestamp(rec.created, tz=UTC)
        data = {
            "ts": ts.isoformat(timespec="milliseconds"),
            "level": rec.levelname,
            "logger": rec.name,
            "message": rec.getMessage(),
        }
        if rec.exc_info:
            data["exception"] = self.formatException(rec.exc_info)
        return json.dumps(data, ensure_ascii=False)

def shutdown_logging() -> None:
    root = logging.getLogger()
    for h in list(root.handlers):
        if getattr(h, _MARK, False):
            root.removeHandler(h)
            h.close()

def setup_logging(settings: Settings) -> logging.Logger:
    for s in (sys.stdout, sys.stderr):
        rc = getattr(s, "reconfigure", None)
        if rc:
            try:
                rc(encoding="utf-8")
            except (OSError, ValueError):
                pass
    root = logging.getLogger()
    root.setLevel(settings.log_level.upper())
    shutdown_logging()
    logs = settings.logs_dir
    logs.mkdir(parents=True, exist_ok=True)
    fh = RotatingFileHandler(
        logs / "assistant.log",
        maxBytes=5_000_000,
        backupCount=5,
        encoding="utf-8",
        delay=True,
    )
    fh.setFormatter(JsonFormat())
    ch = logging.StreamHandler(sys.stdout)
    ch.setFormatter(logging.Formatter(
        "%(asctime)s %(levelname)-8s %(name)s: %(message)s",
        "%Y-%m-%d %H:%M:%S",
    ))
    # The console shares the dialogue: routine INFO lines (registering tools,
    # choosing a provider) would scroll the answer away. They stay in the log
    # file, and only warnings and errors reach the terminal unless the user
    # deliberately lowers the level with ASSISTANT_LOG_LEVEL.
    console_level = max(logging.WARNING, root.level)
    ch.setLevel(console_level)
    fh.setLevel(logging.DEBUG)
    flt = RedactingFilter()
    fh.addFilter(flt)
    ch.addFilter(flt)
    setattr(fh, _MARK, True)
    setattr(ch, _MARK, True)
    root.addHandler(fh)
    root.addHandler(ch)
    return logging.getLogger("assistant")
