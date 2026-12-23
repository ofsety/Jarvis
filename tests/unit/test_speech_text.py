"""Spoken form of answers: units in words with agreement, declined names."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

pytest.importorskip("pymorphy3")

from assistant.voice.speech_text import inflect_name, normalize_for_speech, number_words, to_whom  # noqa: E402


@pytest.mark.parametrize(("written", "spoken"), [
    ("Сейчас в Севилье 11°, ветер 5 м/с.", "Сейчас в Севилье одиннадцать градусов, ветер пять метров в секунду."),
    ("Днём 21 °C, ночью -3°.", "Днём двадцать один градус, ночью минус три градуса."),
    ("Около 2°, к вечеру до 1°.", "Около двух градусов, к вечеру до одного градуса."),
    ("Будет от 21 до 25 градусов.", "Будет от двадцати одного до двадцати пяти градусов."),
    ("Сегодня от -2 до +3°.", "Сегодня от минус двух до плюс трёх градусов."),
    ("Температура 10–12°C.", "Температура от десяти до двенадцати градусов."),
    ("Влажность 45%, заряд 100%.", "Влажность сорок пять процентов, заряд сто процентов."),
    ("Выросло на 1,3%.", "Выросло на 1,3 процента."),
    ("Осталось 11,5 км.", "Осталось одиннадцать с половиной километров."),
    ("Сейчас 11 градус.", "Сейчас одиннадцать градусов."),  # the model's own wrong agreement
    ("При 5 градусах лёд тает.", "При пяти градусах лёд тает."),
    ("Ждать 22 минуты.", "Ждать двадцать две минуты."),
    ("Около 1 минуты.", "Около одной минуты."),
    ("Цена 100 руб.", "Цена сто рублей."),
    ("Это $5, т.е. недорого.", "Это пять долларов, то есть недорого."),
    ("Давление 760 мм рт. ст.", "Давление семьсот шестьдесят миллиметров ртутного столба."),
    ("Итого 2 000 000 ₽.", "Итого два миллиона рублей."),
])
def test_units_are_said_in_words(written: str, spoken: str) -> None:
    assert normalize_for_speech(written) == spoken


@pytest.mark.parametrize("text", [
    "Это 2026 год, встреча в 14:30.",  # years and times: the synthesizer reads them
    "У меня 3 задачи.",                # no unit: left alone
    "Hello, it is 11°F",               # not Russian: untouched
    "",
])
def test_other_text_is_untouched(text: str) -> None:
    assert normalize_for_speech(text) == text


def test_number_words_cases() -> None:
    assert number_words(21, "gent") == "двадцати одного"
    assert number_words(1, "gent", "femn") == "одной"
    assert number_words(2, "nomn", "femn") == "две"
    assert number_words(1000) == "тысяча"
    assert number_words(2021) == "две тысячи двадцать один"


@pytest.mark.parametrize(("name", "dative"), [
    ("Матвей", "Матвею"), ("Матвей Иванов", "Матвею Иванову"), ("Анна Кузнецова", "Анне Кузнецовой"),
    ("Мама", "Маме"), ("Илья Петрович", "Илье Петровичу"), ("Саша 🎸", "Саше"),
])
def test_names_in_dative(name: str, dative: str) -> None:
    assert to_whom(name) == dative


def test_non_names() -> None:
    assert to_whom("Работа") == "контакту «Работа»"
    assert to_whom("Семья", "group") == "в чат «Семья»"
    assert to_whom("Alex") == "Alex" and to_whom("@igor") == "@igor"
    assert inflect_name("Матвей", "ablt") == "Матвеем"


def test_channel_speaks_the_normalized_text() -> None:
    from assistant.voice.channel import VoiceChannel

    said: list[str] = []

    class TTS:
        def synthesize(self, text, **kw):
            said.append(text)
            return SimpleNamespace(success=True, duration=0.0, audio_data=None, error=None)

    VoiceChannel(stt=SimpleNamespace(), tts=TTS()).speak("Сейчас 11°.")
    assert said == ["Сейчас одиннадцать градусов."]


def test_telegram_confirmation_sounds_natural(tmp_path) -> None:
    from assistant.memory.contacts import ContactStore
    from assistant.memory.database import Database
    from assistant.tools.messaging import RecipientResolver, TelegramSendTool
    from assistant.tools.telegram_service import Peer

    class TG:
        def ready(self):
            return True

        def dialogs(self, limit=200, refresh=False):
            return [Peer(1, "Матвей", "matvey"), Peer(2, "Семья", "", "group")]

        def lookup_username(self, username):
            return None

    db = Database(tmp_path / "m.db")
    try:
        tool = TelegramSendTool(RecipientResolver(TG(), SimpleNamespace(contacts=ContactStore(db))))
        assert tool.confirm_phrase({"recipient": "Матвей", "text": "Привет"}) == \
            "Отправляем Матвею в Телеграм: «Привет»?"
        assert tool.confirm_phrase({"recipient": "Семья", "text": "Буду в семь"}) == \
            "Отправляем в чат «Семья» в Телеграм: «Буду в семь»?"
    finally:
        db.close()


def test_style_prompt_asks_for_live_language() -> None:
    from assistant.agent.style import VOICE_TURN_NOTE, ReplyStyle

    prompt = ReplyStyle().prompt()
    assert "напишу Матвею" in prompt and "одиннадцать градусов" in prompt
    assert "склонённые имена" in VOICE_TURN_NOTE
