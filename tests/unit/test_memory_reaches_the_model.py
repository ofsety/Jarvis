"""What was saved by hand is known to every model; one voice; noise is not a request."""
from __future__ import annotations

import pytest

from assistant.config.secrets import ApiKey
from assistant.llm.base import Message
from assistant.llm.keypool import KeyPool
from assistant.memory.models import MemoryEntry, MemoryType
from assistant.tools.memory_tools import MemorySearchTool
from assistant.voice.cartesia_tts import CartesiaTTS
from assistant.voice.cloud_stt import is_phantom
from assistant.voice.config import SpeechConfig
from tests.unit.test_style import app  # noqa: F401 - fixture


@pytest.fixture()
def session(app):  # noqa: F811
    s = app.session
    s.memory.store(MemoryEntry("Пользователь живёт в Севилье", MemoryType.FACT, source="user"))
    s.memory.store(MemoryEntry("Юзернейм мамы в телеграме: @mama_test", MemoryType.PREFERENCE, source="user"))
    s.contacts.add("Мама", "telegram", "@mama_test", "")
    s.contacts.add("Мария Петрова", "telegram", "@masha", "")
    return s


def test_contact_is_in_the_prompt_in_any_case(session) -> None:
    block, _ = session.memory_block("m", query="Открой чат с мамой в Телеграме.")
    assert "- Мама: telegram @mama_test" in block and "@masha" not in block
    assert "@masha" in session.memory_block("m", query="напиши Марии Петровой")[0]
    assert "КОНТАКТЫ" not in session.memory_block("m", query="который час")[0]


def test_contact_stays_known_in_the_next_question(session) -> None:
    session.ensure_conversation()
    session.conversations.append(session.conversation_id, Message("user", "Открой чат с мамой"))
    assert "@mama_test" in session.memory_block("m", query="Посмотри в памяти, там написано.")[0].split("КОНТАКТЫ")[1]


@pytest.mark.parametrize("query", ["вся память", "где живёт пользователь", "Мама", "юзернейм мамы"])
def test_search_hides_nothing_of_a_small_memory(session, query) -> None:
    found = MemorySearchTool(session).execute(query=query).data
    assert {"Пользователь живёт в Севилье", "Юзернейм мамы в телеграме: @mama_test"} <= {f.get("content") for f in found}
    if "мам" in query.lower():
        assert found[0] == {"contact_id": found[0]["contact_id"], "type": "contact", "name": "Мама", "app": "telegram",
                            "username": "@mama_test"}


def test_foreign_words_keep_the_voice() -> None:
    tts = CartesiaTTS(KeyPool("cartesia", [ApiKey("CARTESIA", 1, "x")]), voices={"ru": "sergei", "es": "marcos"},
                      config=SpeechConfig(language="ru"))
    assert {tts.voice_for(lang) for lang in ("ru", "uk", "en", "es")} == {"sergei"}


@pytest.mark.parametrize("text, phantom", [
    ("Редактор субтитров А.Семкин Корректор А.Егорова", True), ("Продолжение следует...", True),
    ("Субтитры сделал DimaTorzok", True), ("Спасибо за просмотр!", True), ("Спасибо", False),
    ("Найди редактор субтитров", False), ("Продолжение следует написать завтра", False)])
def test_subtitles_out_of_noise(text, phantom) -> None:
    assert is_phantom(text) is phantom
