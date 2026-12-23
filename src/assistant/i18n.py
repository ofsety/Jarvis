"""Interface language: Russian is the source, other languages come from ``locales/*.json``.

``tr("Готово шагов: {0}", n)`` looks the Russian text up in the catalog of the
current language and fills the numbered places. A text that has no
translation stays Russian, so nothing ever disappears. Tables that exist
before the language is known (module constants) hold the Russian text and are
translated where they are shown.

``{"app": {...}, "page": {...}}``: "app" is used by Python, "page" by the web
interface (served as ``lang.js``, see ui_web/host.py).
"""
from __future__ import annotations

import json
import logging
from functools import lru_cache
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

LOCALES = Path(__file__).resolve().parent / "locales"
#: Languages Jarvis can answer in (code, name shown in the switch).
LANGUAGES: tuple[tuple[str, str], ...] = (("ru", "Русский"), ("en", "English"), ("es", "Español"))

_current = "ru"


@lru_cache(maxsize=8)
def _load(lang: str) -> dict[str, dict[str, str]]:
    path = LOCALES / f"{lang}.json"
    if not path.is_file():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        logger.warning("translation file %s cannot be read", path.name, exc_info=True)
        return {}


def catalog(lang: str, part: str = "app") -> dict[str, str]:
    return _load(lang).get(part, {})


def language() -> str:
    return _current


def set_language(lang: str) -> None:
    global _current
    _current = lang if lang in dict(LANGUAGES) else "ru"


def page_language() -> str:
    """The language of the web interface: Russian unless it is translated."""
    return _current if catalog(_current, "page") else "ru"


def tr(text: str, *args: Any) -> str:
    """``text`` in the current language; ``args`` fill ``{0}``, ``{1}``..."""
    found = catalog(_current).get(text, text)
    if not args:
        return found
    try:
        return found.format(*args)
    except (IndexError, KeyError, ValueError):  # a broken translation must not break the answer
        logger.warning("bad translation of %r", text[:80])
        return text.format(*args)


def tr_tree(value: Any) -> Any:
    """Translate the descriptions inside a tool schema; names and enums stay."""
    if isinstance(value, dict):
        return {k: tr(v) if k == "description" and isinstance(v, str) else tr_tree(v) for k, v in value.items()}
    if isinstance(value, list):
        return [tr_tree(v) for v in value]
    return value


__all__ = ["LANGUAGES", "catalog", "language", "page_language", "set_language", "tr", "tr_tree"]
