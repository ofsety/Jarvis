"""LIVE checks against the real APIs with keys from ~/.config/jarvis/secrets.env.

Skipped unless ``JARVIS_LIVE=1``. They use free endpoints only, send tiny
requests, and never print key values. Run:

    set JARVIS_LIVE=1 && .venv\\Scripts\\python -m pytest tests/live -q
"""
from __future__ import annotations

import os

import pytest

pytestmark = pytest.mark.skipif(os.environ.get("JARVIS_LIVE") != "1", reason="live API tests: set JARVIS_LIVE=1")


@pytest.fixture(scope="module")
def providers():
    from assistant.llm.factory import build_providers

    return build_providers()


def _ready(providers, prefix: str):
    return [e.provider for e in providers.chain
            if e.status == "ready" and e.provider is not None and e.ref.startswith(prefix)]


@pytest.mark.parametrize("prefix", ["nvidia:", "groq:", "openrouter:"])
def test_chat_completion(providers, prefix) -> None:
    from assistant.llm.base import Message

    ready = _ready(providers, prefix)
    if not ready:
        pytest.skip(f"no {prefix} keys / models")
    resp = ready[0].generate([Message("user", "Ответь одним словом: работает")])
    assert resp.message.content.strip()


def test_tool_call_roundtrip_groq(providers) -> None:
    import json

    from assistant.llm.base import Message, ToolSpec

    ready = _ready(providers, "groq:")
    if not ready:
        pytest.skip("no groq keys")
    p = ready[0]
    tool = ToolSpec("get_time", "Текущее время", {"type": "object", "properties": {}})
    first = p.generate([Message("user", "Который час? Вызови инструмент get_time.")], [tool])
    assert first.message.tool_calls, "model did not call the tool"
    call = first.message.tool_calls[0]
    final = p.generate([
        Message("user", "Который час? Вызови инструмент get_time."),
        first.message,
        Message("tool", json.dumps({"time": "12:34"}), tool_call_id=call.id, name=call.name),
    ], [tool])
    assert "12" in final.message.content


def test_cartesia_tts_to_groq_stt(providers) -> None:
    from assistant.voice import SpeechConfig, build_stt, build_tts

    tts = build_tts(providers, SpeechConfig(language="ru"))
    stt = build_stt(providers, SpeechConfig(language="ru"))
    if not providers.pool("cartesia").has_keys or not providers.pool("groq").has_keys:
        pytest.skip("needs Cartesia and Groq keys")
    audio = tts.synthesize("Привет, это проверка связи.", language="ru")
    assert audio.success and audio.audio_data[:4] == b"RIFF" and 0.5 < audio.duration < 10
    text = stt.transcribe(audio.audio_data, language="ru").text.lower()
    assert "провер" in text


def test_openrouter_catalog_has_free_tool_models() -> None:
    from assistant.llm.openrouter import free_tool_models

    models = free_tool_models()
    assert models and all(m["id"].endswith(":free") or m["id"] == "openrouter/free" for m in models)
