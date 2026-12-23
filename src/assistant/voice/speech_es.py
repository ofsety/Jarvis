"""Spanish text as a person would say it, right before speech synthesis.

The Spanish half of speech_text.py: numbers with units become words that
agree with the noun («21 °C» → «veintiún grados», «1 h» → «una hora»,
«2,5 %» → «dos coma cinco por ciento», «10–12 km» → «de diez a doce
kilómetros»), and a few written abbreviations are spelled out.
"""
from __future__ import annotations

import re

_UNITS = ("cero uno dos tres cuatro cinco seis siete ocho nueve diez once doce trece catorce quince dieciséis "
          "diecisiete dieciocho diecinueve veinte veintiuno veintidós veintitrés veinticuatro veinticinco "
          "veintiséis veintisiete veintiocho veintinueve").split()
_TENS = ("", "", "", "treinta", "cuarenta", "cincuenta", "sesenta", "setenta", "ochenta", "noventa")
_HUNDREDS = ("", "ciento", "doscientos", "trescientos", "cuatrocientos", "quinientos", "seiscientos",
             "setecientos", "ochocientos", "novecientos")

#: written unit -> (one, many, words after, feminine)
_UNIT_WORDS: tuple[tuple[str, tuple[str, str, str, bool]], ...] = (
    (r"[°º]\s?C\b", ("grado", "grados", "", False)),
    (r"[°º]\s?F\b", ("grado", "grados", " Fahrenheit", False)),
    (r"[°º](?![\wªº])", ("grado", "grados", "", False)),
    (r"%", ("por ciento", "por ciento", "", False)),
    (r"km/h\b", ("kilómetro", "kilómetros", " por hora", False)),
    (r"m/s\b", ("metro", "metros", " por segundo", False)),
    (r"hPa\b", ("hectopascal", "hectopascales", "", False)),
    (r"km\b", ("kilómetro", "kilómetros", "", False)),
    (r"mm\b", ("milímetro", "milímetros", "", False)),
    (r"cm\b", ("centímetro", "centímetros", "", False)),
    (r"kg\b", ("kilo", "kilos", "", False)),
    (r"GB\b", ("giga", "gigas", "", False)),
    (r"MB\b", ("mega", "megas", "", False)),
    (r"m\b(?!/)", ("metro", "metros", "", False)),
    (r"€", ("euro", "euros", "", False)),
    (r"(?:EUR|euros?)\b", ("euro", "euros", "", False)),
    (r"\$", ("dólar", "dólares", "", False)),
    (r"£", ("libra", "libras", "", True)),
    (r"min\b\.?", ("minuto", "minutos", "", False)),
    (r"(?:seg|s)\b\.?", ("segundo", "segundos", "", False)),
    (r"(?:horas?|h)\b", ("hora", "horas", "", True)),
    (r"grados?\b", ("grado", "grados", "", False)),
    (r"minutos?\b", ("minuto", "minutos", "", False)),
    (r"segundos?\b", ("segundo", "segundos", "", False)),
    (r"kilómetros?\b", ("kilómetro", "kilómetros", "", False)),
    (r"metros?\b", ("metro", "metros", "", False)),
)

#: 1.500 and 1 500 are thousands in Spain, 2,5 and 2.5 are fractions
_NUM = r"\d{1,3}(?:[. \u00a0]\d{3})+(?!\d)|\d+"
_FRACTION = r"(?:[.,](\d{1,2})(?!\d))?"
_LIMIT = 10**12

_ABBREVIATIONS = (
    (r"\bp\.\s?ej\.", "por ejemplo"),
    (r"\bEE\.\s?UU\.", "Estados Unidos"),
    (r"\betc\.", "etcétera"),
    (r"\bn\.?\s?º\s?", "número "),
    (r"\s*(?:→|->|=>)\s*", ", "),
    (r"https?://\S+", "enlace"),
)


def _below_1000(n: int, feminine: bool, before_noun: bool) -> str:
    if n == 100:
        return "cien"
    hundreds, rest = divmod(n, 100)
    words = []
    if hundreds:
        word = _HUNDREDS[hundreds]
        words.append(word[:-2] + "as" if feminine and hundreds > 1 else word)
    if rest:
        if rest < 30:
            word = _UNITS[rest]
        else:
            tens, unit = divmod(rest, 10)
            word = _TENS[tens] + (f" y {_UNITS[unit]}" if unit else "")
        if word.endswith("uno"):
            if feminine:
                word = word[:-1] + "a"
            elif before_noun:
                word = "veintiún" if word == "veintiuno" else word[:-1]
        words.append(word)
    return " ".join(words)


def number_words(n: int, feminine: bool = False, before_noun: bool = False) -> str:
    """0 ≤ n < 10¹²: «veintiún» before a masculine noun, «veintiuna» before a feminine one."""
    if n == 0:
        return "cero"
    millions, rest = divmod(n, 10**6)
    thousands, units = divmod(rest, 1000)
    words = []
    if millions:
        words.append("un millón" if millions == 1 else f"{number_words(millions, False, True)} millones")
    if thousands:
        words.append("mil" if thousands == 1 else f"{_below_1000(thousands, feminine, True)} mil")
    if units:
        words.append(_below_1000(units, feminine, before_noun))
    return " ".join(words)


def _int(text: str) -> int:
    return int(re.sub(r"\D", "", text))


def _fraction(digits: str) -> str:
    zeros = len(digits) - len(digits.lstrip("0"))
    return " ".join(["cero"] * zeros + ([number_words(int(digits))] if digits.strip("0") else []))


def _say(n: int, fraction: str | None, unit: tuple[str, str, str, bool]) -> str:
    one, many, after, feminine = unit
    if fraction and fraction.strip("0"):
        return f"{number_words(n)} coma {_fraction(fraction.rstrip('0'))} {many}{after}"
    if one == many:  # «veintiuno por ciento»
        return f"{number_words(n)} {many}{after}"
    noun = one if n == 1 else many
    link = "de " if n >= 10**6 and n % 10**6 == 0 else ""
    return f"{number_words(n, feminine, True)} {link}{noun}{after}"


def normalize(text: str) -> str:
    for pattern, words in _ABBREVIATIONS:
        text = re.sub(pattern, words, text)
    for pattern, unit in _UNIT_WORDS:
        def pair(m: re.Match[str], unit: tuple[str, str, str, bool] = unit) -> str:
            a, b = _int(m.group(1)), _int(m.group(2))
            if a >= _LIMIT or b >= _LIMIT:
                return m.group(0)
            return f"de {number_words(a, unit[3])} a {_say(b, None, unit)}"

        def single(m: re.Match[str], unit: tuple[str, str, str, bool] = unit) -> str:
            n = _int(m.group(2))
            if n >= _LIMIT:
                return m.group(0)
            sign = {"-": "menos ", "−": "menos ", "+": "más "}.get(m.group(1) or "", "")
            return sign + _say(n, m.group(3), unit)

        if pattern in ("€", r"\$", "£"):  # «$5»
            text = re.sub(rf"{pattern}\s?({_NUM}){_FRACTION}",
                          lambda m, unit=unit: _say(_int(m.group(1)), m.group(2), unit), text)
        text = re.sub(rf"(?<![\w.,])({_NUM})\s?[-–—]\s?({_NUM})\s?{pattern}", pair, text)
        text = re.sub(rf"(?:(?<![\w.,])([+\-−]))?(?<![\w.,])({_NUM}){_FRACTION}\s?{pattern}", single, text)
    return text


def to_whom(name: str, kind: str = "user") -> str:
    """«a Marta», «al chat «Trabajo»»."""
    return f"al chat «{name}»" if kind in ("group", "channel") else f"a {name}"


__all__ = ["normalize", "number_words", "to_whom"]
