"""Spanish: nothing is left untranslated, and Jarvis hears, understands and speaks it."""
from __future__ import annotations

import ast
import json
import re
from pathlib import Path

import pytest

from assistant import i18n
from assistant.i18n import catalog, set_language, tr
from assistant.ui_web import STATIC, theme
from tests.unit.test_qt_gui import gui_app, qapp  # noqa: F401 - fixtures
from tests.unit.test_web_ui import call, window  # noqa: F401 - fixture

SRC = Path(i18n.__file__).parent
CYRILLIC = re.compile("[а-яё]", re.I)
APP, PAGE = catalog("es", "app"), catalog("es", "page")


def _marked() -> set[str]:
    """Every text given to ``tr`` in the program."""
    found = set()
    for path in SRC.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "tr" and node.args:
                found |= {c.value for c in ast.walk(node.args[0])
                          if isinstance(c, ast.Constant) and isinstance(c.value, str) and CYRILLIC.search(c.value)}
    return found


def test_every_text_of_the_program_is_translated() -> None:
    marked = _marked()
    assert len(marked) > 700
    assert not marked - set(APP)


def test_every_text_of_the_page_is_translated() -> None:
    used = set()
    for path in (STATIC / "js").glob("*.js"):
        used |= {json.loads(m) for m in re.findall(r'\btr\(("(?:[^"\\]|\\.)*")', path.read_text(encoding="utf-8"))
                 if CYRILLIC.search(m)}
    assert len(used) > 300 and used == set(PAGE)


@pytest.mark.parametrize("part", [APP, PAGE], ids=["app", "page"])
def test_translations_keep_the_places_for_values(part) -> None:
    for text, spanish in part.items():
        assert sorted(set(re.findall(r"\{\w+\}", text))) == sorted(set(re.findall(r"\{\w+\}", spanish))), text
        assert spanish.strip() or not text.strip(), text
        left = CYRILLIC.findall(spanish.replace("Саша Бас", "").replace("Українська", "").replace("Русский", ""))
        assert not left, spanish


def test_tables_shown_to_the_user_are_translated() -> None:
    from assistant.agent import guides, style
    from assistant.core.events import KINDS
    from assistant.tools.selection import GROUP_ABOUT
    from assistant.ui_web import api

    texts = [*GROUP_ABOUT.values(), *theme.ACCENTS, *theme.PATTERNS.values(),
             *(b.name for b in theme.BASES.values()), *(x for s in theme.STYLES.values() for x in s[:2]),
             *(n for n, _ in theme.LIGHTS.values()), *(x for pair in theme.FONT_SETS.values() for x in pair),
             *guides._DAYS, *guides._MONTHS, *KINDS.values(), style.VOICE_TURN_NOTE]
    for table in (api.TOOL_TEXT, api.TOOL_NOTES, api.GROUP_TEXT, api.MEMORY_TYPES, api.NOTE_TITLES, api.TASK_STATUS,
                  api.KEY_STATUS, api.CHECKPOINT_REASON):
        texts += table.values()
    from assistant.tools.telegram_service import LOGIN_ERRORS

    texts += LOGIN_ERRORS.values()
    texts += [text for action in api.QUICK_ACTIONS for text in action]
    assert not [t for t in texts if isinstance(t, str) and CYRILLIC.search(t) and t not in APP]


def test_everything_the_page_and_the_model_get_is_spanish(window) -> None:  # noqa: F811
    """The real window and all tools: no Russian in the prompt, the tools or the data of any page."""
    from assistant.app import system_prompt

    call(window, "lang.set", "es")
    assert window.pushed[-1] == ("lang", {"lang": "es", "page": "es"})
    assert window.app.lang == "es"
    seen = {"prompt": system_prompt("es")}
    for tool in window.app.registry.list_tools():
        seen[tool.name] = tool.to_spec()
    for method in ("state", "home", "voice", "models", "tools", "activity", "settings", "setup", "look", "chat"):
        seen[method] = call(window, method)
    for tab in ("facts", "contacts", "projects", "tasks", "checkpoints"):
        seen[tab] = call(window, "memory", tab)
    for what, value in seen.items():
        text = json.dumps(value, ensure_ascii=False, default=str).replace("Саша Бас", "").replace("Українська", "")
        found = re.search(r".{0,60}[а-яё].{0,60}", text.replace("Русский", ""), re.I)
        assert not found, (what, found.group())


def test_unknown_text_and_language_stay_russian() -> None:
    set_language("es")
    assert tr("Нет такого текста {0}", 5) == "Нет такого текста 5"
    set_language("xx")
    assert i18n.language() == "ru" and tr("Готово") == "Готово"
    set_language("en")
    assert i18n.page_language() == "ru"      # English answers, Russian interface


# --- speech ------------------------------------------------------------------------------

@pytest.mark.parametrize(("text", "spoken"), [
    ("Hace 21 °C", "veintiún grados"), ("El 40 %", "cuarenta por ciento"),
    ("Viento de 5 km/h", "cinco kilómetros por hora"),
])
def test_spanish_numbers_are_spoken_as_words(text, spoken) -> None:
    from assistant.voice import speech_es

    assert spoken in speech_es.normalize(text)


def test_spanish_yes_no_and_stop() -> None:
    from assistant.voice import hands_free as hf

    set_language("es")
    assert hf.parse_yes_no("sí, claro") is True and hf.parse_yes_no("vale") is True
    assert hf.parse_yes_no("claro que no") is False and hf.parse_yes_no("no, mejor no") is False
    assert hf.is_stop_phrase("para") and hf.is_stop_phrase("cancela") and not hf.is_stop_phrase("para mañana")


def test_spanish_words_open_the_right_tools() -> None:
    from assistant.tools.selection import select_groups

    for text, group in (("¿qué hay de nuevo en Telegram?", "messaging"), ("sube el volumen", "media"),
                        ("haz una captura de pantalla", "screen"), ("pásalo al móvil", "phone"),
                        ("abre la carpeta de descargas", "files")):
        assert group in select_groups(text), text


def test_wake_word_uses_the_model_of_the_language() -> None:
    from assistant.voice import wakeword as w

    assert "-es-" in w.vosk_model_name(w.WakeConfig(language="es")) and "-ru-" in w.vosk_model_name(w.WakeConfig())


def test_language_switch_reloads_the_page_in_spanish() -> None:
    pytest.importorskip("PySide6.QtWebEngineCore")
    from assistant.ui_web.host import static_file

    assert b'"lang": "ru"' in static_file("/lang.js")[1]
    set_language("es")
    script = static_file("/lang.js")[1].decode()
    assert '"lang": "es"' in script and "Ajustes" in script
    assert b'<html lang="es"' in static_file("/index.html")[1]
