"""Style packs: whole interface styles that live outside the program.

A pack is a folder in ``data/styles`` with a ``style.json``; Jarvis finds it at
the start and shows it next to the built-in styles. It may bring CSS, scripts
(loaded after the page's own), pictures and videos, and its own base colors.
The program itself knows nothing about any particular pack, so a style with
files that must not be published simply stays in that folder.

Only the files with a known extension that lie directly in the folder are
served. A script of a pack runs in the Jarvis page: like the page itself it has
no network and no files, only the methods of api.py. Still, install only packs
you trust.
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from assistant.ui_web import theme

logger = logging.getLogger(__name__)

SUFFIXES = frozenset({".css", ".js", ".webm", ".mp4", ".jpg", ".png", ".webp", ".woff2"})
_KEY = re.compile(r"[a-z][a-z0-9-]{1,23}")
_FILE = re.compile(r"[\w-]+(?:\.[\w-]+)+", re.ASCII)

#: What the program had before any pack was installed.
_BUILT_IN = (dict(theme.STYLES), dict(theme.BASES), dict(theme.FORMER))


@dataclass(frozen=True)
class Pack:
    key: str
    root: Path
    files: tuple[str, ...]
    #: The voice Jarvis has in this style until the user picks another: language -> voice.
    voices: dict[str, str] = field(default_factory=dict)
    #: What he may say when he is called in this style: language -> phrases.
    greetings: dict[str, tuple[str, ...]] = field(default_factory=dict)

    def with_suffix(self, suffix: str) -> list[str]:
        return [f"styles/{self.key}/{name}" for name in self.files if name.endswith(suffix)]


PACKS: dict[str, Pack] = {}


def styles_dir() -> Path:
    from assistant.config.settings import load_settings

    return load_settings().data_dir / "styles"


def install(root: Path | None = None) -> dict[str, Pack]:
    """Find the packs and add their styles to theme.py (again from the built-in state)."""
    for table, first in zip((theme.STYLES, theme.BASES, theme.FORMER), _BUILT_IN, strict=True):
        table.clear()
        table.update(first)
    PACKS.clear()
    root = root or styles_dir()
    for path in sorted(root.glob("*/style.json")) if root.is_dir() else []:
        try:
            pack = _load(path)
        except (OSError, ValueError, LookupError, TypeError, AttributeError) as exc:
            logger.warning("style pack %s skipped: %s", path.parent.name, exc)
            continue
        PACKS[pack.key] = pack
        logger.info("style pack %s: %d files", pack.key, len(pack.files))
    return PACKS


def _load(path: Path) -> Pack:
    raw: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    key = path.parent.name
    if not _KEY.fullmatch(key) or key in theme.STYLES:
        raise ValueError("the folder name must be a new short name (a-z, 0-9, -)")
    bases = {}
    for name, base in (raw.get("bases") or {}).items():
        colors = [theme.valid_color(base.get(part)) for part in ("paper", "ink", "accent")]
        if not _KEY.fullmatch(name) or name in theme.BASES or not all(colors):
            raise ValueError(f"wrong base color {name!r}")
        bases[name] = theme.Base(_words(base["name"]), *colors)
    allowed = tuple(k for k in raw.get("use_bases") or bases or theme.OPEN_BASES if k in bases or k in theme.BASES)
    first = raw.get("base") or allowed[0]
    font = raw.get("font", theme.FONT_SET)
    if first not in allowed or font not in theme.FONT_SETS:
        raise ValueError("unknown base color or font set")
    files = tuple(sorted(p.name for p in path.parent.iterdir()
                         if p.is_file() and p.suffix in SUFFIXES and _FILE.fullmatch(p.name)))
    image = raw.get("image", "")
    if image and image not in files:
        raise ValueError(f"no picture {image!r}")
    theme.BASES.update(bases)
    theme.STYLES[key] = theme.Style(_words(raw["name"]), _words(raw.get("note", "")), font, first, allowed,
                                    f"styles/{key}/{image}" if image else "")
    # Names of its own for the built-in styles, and what a style was called in older settings.
    for style, name in (raw.get("rename") or {}).items():
        if style in theme.STYLES:
            theme.STYLES[style] = theme.STYLES[style]._replace(name=_words(name))
    theme.FORMER.update({str(old): str(new) for old, new in (raw.get("former") or {}).items()})
    return Pack(key, path.parent, files, {str(k): str(v) for k, v in (raw.get("voice") or {}).items()},
                {str(k): tuple(str(x)[:120] for x in v)[:8] for k, v in (raw.get("greetings") or {}).items()})


def _words(value: Any) -> Any:
    """A text, or a text per language: ``{"en": "Snow", "es": "Nieve"}``."""
    if isinstance(value, dict) and value:
        return {str(k): str(v) for k, v in value.items()}
    return str(value)


def pack_file(name: str) -> Path | None:
    """``<pack>/<file>`` as a path on the disk; None if no pack has it."""
    key, _, file = name.partition("/")
    pack = PACKS.get(key)
    return pack.root / file if pack is not None and file in pack.files else None


def voices_of(style: str) -> dict[str, str]:
    pack = PACKS.get(style)
    return dict(pack.voices) if pack is not None else {}


def greetings_of(style: str, lang: str) -> tuple[str, ...]:
    pack = PACKS.get(style)
    return pack.greetings.get(lang, ()) if pack is not None else ()


def page_files() -> dict[str, list[str]]:
    """What each pack brought, for its script."""
    return {key: list(pack.files) for key, pack in PACKS.items()}


__all__ = ["PACKS", "Pack", "greetings_of", "install", "pack_file", "page_files", "styles_dir", "voices_of"]
