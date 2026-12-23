"""Styles from ``data/styles``: what is accepted, what is served, what stays untouched."""
from __future__ import annotations

import json

import pytest

from assistant.i18n import set_language
from assistant.ui_web import packs, theme
from assistant.ui_web.theme import Look

PACK = {
    "name": {"ru": "Лёд", "en": "Ice", "es": "Hielo"}, "note": "x", "font": "forum", "image": "card.jpg",
    "bases": {"ice": {"name": "Лёд", "paper": "#f3f5f8", "ink": "#20242e", "accent": "#1f3a78"}},
    "rename": {"classic": "Шар"}, "former": {"ball": "classic"},
}


@pytest.fixture
def ice(tmp_path):
    root = tmp_path / "styles" / "ice"
    root.mkdir(parents=True)
    (root / "style.json").write_text(json.dumps(PACK), encoding="utf-8")
    for name in ("card.jpg", "style.css", "style.js", "loop.webm", "secret.txt"):
        (root / name).write_bytes(b"v")
    assert list(packs.install()) == ["ice"]
    return root


def test_pack_adds_a_style_with_its_own_colors(ice) -> None:
    assert list(theme.STYLES) == ["pixel", "classic", "ice"]
    look = Look().merged({"style": "ice"})
    assert (look.base, look.font, look.accent) == ("ice", "forum", "#1f3a78")
    assert look.merged({"base": "wine"}).base == "ice"          # only its own colors
    assert "ice" not in theme.STYLES["pixel"].bases
    assert Look.from_config(look.to_config()) == look
    set_language("es")
    assert theme.label(theme.STYLES["ice"].name) == "Hielo"
    assert theme.label(theme.STYLES["classic"].name) == "Шар"


def test_settings_under_an_older_name_are_kept(ice) -> None:
    look = Look.from_config({"style": "ball", "ball": {"base": "forest"}, "pixel": {"base": "wine"}})
    assert look.style == "classic" and look.base == "forest" and look.skins["pixel"].base == "wine"


def test_without_packs_only_the_built_in_styles_remain(ice) -> None:
    (ice / "style.json").unlink()
    packs.install()
    assert list(theme.STYLES) == ["pixel", "classic"] and "ice" not in theme.BASES and not theme.FORMER
    assert theme.label(theme.STYLES["classic"].name) == "Классика"
    assert Look.from_config({"style": "ice"}).style == "pixel"


@pytest.mark.parametrize("change", [
    {"bases": {"ice": {"name": "x", "paper": "red;}", "ink": "#000000", "accent": "#000000"}}},
    {"bases": {"white": {"name": "x", "paper": "#ffffff", "ink": "#000000", "accent": "#000000"}}},
    {"font": "comic"}, {"image": "../../x.jpg"}, {"base": "nowhere"}, {"name": None, "bases": 5},
])
def test_a_broken_pack_is_skipped(ice, change) -> None:
    (ice / "style.json").write_text(json.dumps({**PACK, **change}), encoding="utf-8")
    assert not packs.install() and list(theme.STYLES) == ["pixel", "classic"]


def test_only_files_of_a_pack_are_served(ice) -> None:
    pytest.importorskip("PySide6.QtWebEngineCore")
    from assistant.ui_web.host import static_file

    assert static_file("/styles/ice/loop.webm") == (b"video/webm", b"v")
    for path in ("/styles/ice/secret.txt", "/styles/ice/style.json", "/styles/ice/../ice/loop.webm", "/styles/no/loop.webm",
                 "/styles/ice/", "/styles/"):
        assert static_file(path) is None, path
    page = static_file("/index.html")[1].decode()
    assert '<link rel="stylesheet" href="styles/ice/style.css">' in page
    assert page.index("js/settings.js") < page.index("styles/ice/style.js") < page.index("js/main.js")
