"""Unit tests for structured logging and secret redaction."""

from __future__ import annotations

import json
import logging

from assistant.config.logging import (
    JsonFormat,
    RedactingFilter,
    redact,
    setup_logging,
)
from assistant.config.settings import Settings


def test_redact_hides_keys() -> None:
    text = "key sk-abcd1234efgh5678 and OPENAI_API_KEY=abc123secret"
    out = redact(text)
    assert "sk-abcd" not in out
    assert "abc123secret" not in out
    assert "[REDACTED]" in out
def test_redact_keeps_normal_words() -> None:
    assert redact("tokenize this please") == "tokenize this please"
def test_filter_rewrites_message() -> None:
    rec = logging.LogRecord("p", logging.INFO, "f", 1, "tok sk-zzzz11112222", None, None)
    RedactingFilter().filter(rec)
    assert rec.getMessage() == "tok [REDACTED]"
def test_json_format_shape() -> None:
    fmt = JsonFormat()
    rec2 = logging.LogRecord("p", logging.WARNING, "f", 1, "hello", None, None)
    data = json.loads(fmt.format(rec2))
    assert data["level"] == "WARNING"
    assert data["message"] == "hello"
def test_setup_logging_writes_redacted_json(tmp_path) -> None:
    settings = Settings(data_dir=tmp_path / "d")
    setup_logging(settings)
    logging.getLogger("probe").warning("call sk-secret9999 now")
    text = (settings.logs_dir / "assistant.log").read_text(encoding="utf-8")
    entry = json.loads(text.splitlines()[-1])
    assert "[REDACTED]" in entry["message"]
    assert "sk-secret9999" not in text
def test_setup_logging_is_idempotent(tmp_path) -> None:
    st = Settings(data_dir=tmp_path / "d2")
    setup_logging(st)
    setup_logging(st)
    hs = logging.getLogger().handlers
    marked = [h for h in hs if getattr(h, "_assistant_handler", False)]
    assert len(marked) == 2
