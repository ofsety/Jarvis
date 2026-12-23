"""Appearance: the styles, and what can be changed inside each of them.

A style is the whole character of the interface (sphere, controls, motion,
chart), not only a font. Every style remembers its own base color, accent,
fonts and lights, so switching back and forth loses nothing. More styles can
come from ``data/styles`` (packs.py). Saved to
``[ui]`` of jarvis.toml: ``style``, ``motion`` and one table per style.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any, NamedTuple

from assistant.i18n import language, tr

#: Accents offered on the page (any other color can be picked too).
ACCENTS: dict[str, str] = {
    "Розовый": "#ff3d8b",
    "Коралловый": "#ff5a36",
    "Жёлтый": "#ffc800",
    "Зелёный": "#00b86b",
    "Голубой": "#00a7e1",
    "Синий": "#2f5bff",
    "Фиолетовый": "#8a3ffc",
    "Свеча": "#ffb35c",
    "Тёмно-синий": "#1f3a78",
}
ACCENT = ACCENTS["Розовый"]


class Base(NamedTuple):
    """A base color with the ink that suits it and the accent it starts with."""
    name: str
    paper: str
    ink: str
    accent: str


#: Base colors. The ink is a tinted counter color, not plain gray; contrast is at least 7:1.
BASES: dict[str, Base] = {
    "white": Base("Белый", "#ffffff", "#000000", "#ff3d8b"),
    "black": Base("Чёрный", "#000000", "#ffffff", "#ff3d8b"),
    "night": Base("Ночь", "#070b16", "#eef2fb", "#ffb35c"),
    "navy": Base("Синий", "#13235c", "#ffeccf", "#ff8f5c"),
    "forest": Base("Лесной", "#0d3227", "#ffe3e0", "#ff8b9a"),
    "wine": Base("Винный", "#420d22", "#dcf7e9", "#5fe0ae"),
    "sun": Base("Солнечный", "#ffd640", "#22104d", "#5a2be0"),
    "sky": Base("Небесный", "#c4e4ff", "#331206", "#d9430b"),
    "lilac": Base("Сиреневый", "#ddd0ff", "#071f14", "#0b7a4b"),
    "mint": Base("Мятный", "#c8f3de", "#3d0a28", "#c81e63"),
}


class Style(NamedTuple):
    name: str
    note: str
    font: str
    base: str
    bases: tuple[str, ...]
    image: str = ""


#: The base colors every built-in style can take.
OPEN_BASES = tuple(BASES)
STYLES: dict[str, Style] = {
    "pixel": Style("Пиксель", "Строки, ступеньки, печатающийся текст", "pixel", "white", OPEN_BASES,
                   "img/style-pixel.webp"),
    "classic": Style("Классика", "Белый шар, ровный свет внутри, обручи", "jost", "night", OPEN_BASES,
                     "img/style-classic.webp"),
}
STYLE = "pixel"
#: Older names of styles in saved settings (old -> new).
FORMER: dict[str, str] = {}

#: Font sets (key -> name, note). The families themselves live in static/fonts.css.
FONT_SETS: dict[str, tuple[str, str]] = {
    "pixel": ("Пиксель", "Pixelify Sans, Tiny5 и IBM Plex Mono"),
    "jost": ("Циркуль", "Jost"),
    "forum": ("Капитель", "Forum и Alegreya Sans"),
    "handjet": ("Матрица", "Handjet"),
    "arcade": ("Аркада", "Press Start 2P и Handjet"),
    "martian": ("Терминал", "Martian Mono"),
    "unbounded": ("Без границ", "Unbounded и Onest"),
    "onest": ("Гротеск", "Onest"),
    "geologica": ("Геология", "Geologica"),
    "dela": ("Плакат", "Dela Gothic One и Onest"),
    "prata": ("Книга", "Prata и Literata"),
}
FONT_SET = "pixel"

PATTERNS: dict[str, str] = {"lines": "Строки", "dots": "Точки", "cross": "Сетка"}

#: Light for each state ("wait" follows the accent when empty).
LIGHTS: dict[str, tuple[str, str]] = {
    "wait": ("Ждёт запроса", ""),
    "listen": ("Слушает", "#ff2d2d"),
    "think": ("Думает", "#7a3cff"),
    "do": ("Делает", "#ff8a00"),
    "speak": ("Говорит", "#00b86b"),
}


def label(name: Any) -> str:
    """A name in the interface language; a style pack may give one text per language."""
    if isinstance(name, dict):
        return str(name.get(language()) or name.get("ru") or next(iter(name.values())))
    return tr(name)


def valid_color(color: Any, default: str = "") -> str:
    text = str(color or "").strip().lower()
    if len(text) == 7 and text[0] == "#" and all(c in "0123456789abcdef" for c in text[1:]):
        return text
    return default


def luminance(color: str) -> float:
    def lin(v: int) -> float:
        c = v / 255
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = (lin(int(color[i:i + 2], 16)) for i in (1, 3, 5))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(one: str, two: str) -> float:
    a, b = sorted((luminance(one), luminance(two)), reverse=True)
    return (a + 0.05) / (b + 0.05)


@dataclass(frozen=True)
class Skin:
    """What the user changed inside one style; an empty value means "as the style has it"."""
    base: str = ""
    accent: str = ""
    font: str = ""
    pattern: str = "lines"
    lights: dict[str, str] = field(default_factory=dict)

    def merged(self, patch: dict[str, Any], style: str) -> Skin:
        skin = self
        if patch.get("base") in STYLES[style].bases and patch["base"] != (skin.base or STYLES[style].base):
            skin = replace(skin, base=str(patch["base"]), accent="")  # a new base brings its own accent
        if "accent" in patch and (patch["accent"] == "" or valid_color(patch["accent"])):
            skin = replace(skin, accent=valid_color(patch["accent"]))
        if patch.get("font") in FONT_SETS:
            skin = replace(skin, font=str(patch["font"]))
        if patch.get("pattern") in PATTERNS:
            skin = replace(skin, pattern=str(patch["pattern"]))
        if isinstance(patch.get("lights"), dict):
            lights = dict(skin.lights)
            for key, value in patch["lights"].items():
                if key in LIGHTS and (value == "" or valid_color(value)):
                    lights[key] = valid_color(value)
            skin = replace(skin, lights={k: v for k, v in lights.items() if v})
        return skin

    def to_config(self) -> dict[str, Any]:
        return {"base": self.base, "accent": self.accent, "font": self.font, "pattern": self.pattern,
                "lights": {k: self.lights.get(k, "") for k in LIGHTS}}


@dataclass(frozen=True)
class Look:
    style: str = STYLE
    motion: bool = True
    skins: dict[str, Skin] = field(default_factory=lambda: {key: Skin() for key in STYLES})

    @classmethod
    def from_config(cls, raw: dict[str, Any] | None) -> Look:
        raw = dict(raw or {})
        for old, new in FORMER.items():
            if isinstance(raw.get(old), dict):
                raw.setdefault(new, raw[old])
            if raw.get("style") == old:
                raw["style"] = new
        look = cls().merged({k: raw[k] for k in ("style", "motion") if k in raw})
        saved = {k: raw[k] for k in STYLES if isinstance(raw.get(k), dict)}
        if not saved:  # settings of the first version belong to «Пиксель», the only style it had
            saved = {"pixel": raw}
        return replace(look, skins={k: s.merged(saved.get(k, {}), k) for k, s in look.skins.items()})

    def merged(self, patch: dict[str, Any]) -> Look:
        """A copy with the valid values of ``patch`` applied to the current (or the new) style."""
        look = self
        if patch.get("style") in STYLES:
            look = replace(look, style=str(patch["style"]))
        if isinstance(patch.get("motion"), bool):
            look = replace(look, motion=patch["motion"])
        skin = look.skin.merged(patch, look.style)
        return look if skin == look.skin else replace(look, skins={**look.skins, look.style: skin})

    def reset(self) -> Look:
        """The current style as it was at first; the other styles stay."""
        return replace(self, motion=True, skins={**self.skins, self.style: Skin()})

    @property
    def skin(self) -> Skin:
        return self.skins[self.style]

    @property
    def base(self) -> str:
        return self.skin.base or STYLES[self.style].base

    @property
    def paper(self) -> str:
        return BASES[self.base].paper

    @property
    def ink(self) -> str:
        return BASES[self.base].ink

    @property
    def dark(self) -> bool:
        return luminance(self.paper) < luminance(self.ink)

    @property
    def accent(self) -> str:
        return self.skin.accent or BASES[self.base].accent

    @property
    def font(self) -> str:
        return self.skin.font or STYLES[self.style].font

    @property
    def pattern(self) -> str:
        return self.skin.pattern

    def light(self, state: str) -> str:
        return self.skin.lights.get(state) or LIGHTS.get(state, ("", ""))[1] or self.accent

    def to_config(self) -> dict[str, Any]:
        return {"style": self.style, "motion": self.motion, **{k: s.to_config() for k, s in self.skins.items()}}

    def to_page(self) -> dict[str, Any]:
        return {"style": self.style, "motion": self.motion, "base": self.base, "paper": self.paper,
                "ink": self.ink, "dark": self.dark, "accent": self.accent, "font": self.font,
                "pattern": self.pattern, "lights": {k: self.light(k) for k in LIGHTS}}
