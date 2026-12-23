"""Text as a person would say it, right before speech synthesis (Russian; Spanish is in speech_es.py).

The LLM is asked to write for the ear (agent/style.py), but symbols still
slip through and Cartesia reads them literally: «11°» comes out as
«одиннадцать градус», «5 м/с» as «пять метров». This module is the safety
net that runs on every spoken text:

* numbers with units are spelled out in words in the right case, and the
  unit agrees with the number: «11°» → «одиннадцать градусов», «от 21 до
  25 °C» → «от двадцати одного до двадцати пяти градусов», «−3°» → «минус
  три градуса», «45%» → «сорок пять процентов», «5 м/с» → «пять метров в
  секунду»;
* a few written abbreviations become words («т. е.» → «то есть»);
* names are put into the case a phrase needs (:func:`to_whom`: «Матвей» →
  «Матвею»).

Morphology comes from pymorphy3 (offline dictionaries). Without it the text
is returned unchanged; nothing here may break speech.
"""

from __future__ import annotations

import logging
import re
import threading
from typing import Any

from assistant.i18n import language
from assistant.voice import speech_es

logger = logging.getLogger(__name__)

_morph: Any = None
_morph_failed = False
_morph_lock = threading.Lock()


def morph() -> Any:
    """Shared pymorphy3 analyzer, or None when it is not installed."""
    global _morph, _morph_failed
    if _morph is None and not _morph_failed:
        with _morph_lock:
            if _morph is None and not _morph_failed:
                try:
                    import pymorphy3

                    _morph = pymorphy3.MorphAnalyzer()
                except Exception as exc:  # missing package or dictionaries
                    _morph_failed = True
                    logger.info("pymorphy3 unavailable, speech text is not normalized: %s", exc)
    return _morph


# --- numbers in words ---------------------------------------------------------

_UNITS = ["", "один", "два", "три", "четыре", "пять", "шесть", "семь", "восемь", "девять"]
_TEENS = ["десять", "одиннадцать", "двенадцать", "тринадцать", "четырнадцать", "пятнадцать",
          "шестнадцать", "семнадцать", "восемнадцать", "девятнадцать"]
_TENS = ["", "", "двадцать", "тридцать", "сорок", "пятьдесят", "шестьдесят", "семьдесят",
         "восемьдесят", "девяносто"]
_HUNDREDS = ["", "сто", "двести", "триста", "четыреста", "пятьсот", "шестьсот", "семьсот",
             "восемьсот", "девятьсот"]
_SCALES = [("тысяча", "femn"), ("миллион", "masc"), ("миллиард", "masc")]

#: case a preposition right before the number asks for (else: nominative,
#: which is also the accusative of these inanimate units: «на 5 градусов»)
_PREP_CASE = {
    "от": "gent", "до": "gent", "около": "gent", "более": "gent", "менее": "gent",
    "свыше": "gent", "из": "gent", "без": "gent", "после": "gent", "кроме": "gent",
    "больше": "gent", "меньше": "gent", "выше": "gent", "ниже": "gent", "с": "gent",
    "для": "gent", "у": "gent", "к": "datv", "при": "loct", "о": "loct", "об": "loct",
}


def _triple(n: int, gender: str) -> list[str]:
    words: list[str] = []
    h, rest = divmod(n, 100)
    if h:
        words.append(_HUNDREDS[h])
    if 10 <= rest < 20:
        words.append(_TEENS[rest - 10])
    else:
        t, u = divmod(rest, 10)
        if t:
            words.append(_TENS[t])
        if u:
            if u == 1:
                words.append({"femn": "одна", "neut": "одно"}.get(gender, "один"))
            elif u == 2:
                words.append("две" if gender == "femn" else "два")
            else:
                words.append(_UNITS[u])
    return words


def _plural_form(n: int) -> str:
    """'one' (1, 21), 'few' (2-4, 22-24) or 'many' (0, 5-20, 25...)."""
    if n % 10 == 1 and n % 100 != 11:
        return "one"
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return "few"
    return "many"


def _inflect(word: str, tags: set[str]) -> str:
    m = morph()
    if m is None:
        return word
    for p in m.parse(word):
        if p.normal_form == word or p.word == word:
            form = p.inflect(tags)
            if form is not None:
                return form.word
    return word


def number_words(n: int, case: str = "nomn", gender: str = "masc") -> str:
    """0 ≤ n < 10¹²: «двадцать одного» for (21, 'gent'); gender is the counted noun's."""
    if n == 0:
        return "ноль" if case == "nomn" else _inflect("ноль", {case})
    groups: list[tuple[list[str], str]] = []  # (words, gender used for them)
    scale = 0
    while n:
        n, part = divmod(n, 1000)
        if part:
            if scale == 0:
                groups.append((_triple(part, gender), gender))
            else:
                noun, noun_gender = _SCALES[scale - 1]
                words = [] if (part == 1 and noun_gender == "femn") else _triple(part, noun_gender)
                form = _plural_form(part)
                if case == "nomn":
                    noun_word = _agree_nomn(noun, part)
                else:
                    noun_word = _inflect(noun, {case, "sing" if form == "one" else "plur"})
                groups.append((words + [noun_word], noun_gender))
        scale += 1
    words: list[str] = []
    for part_words, part_gender in reversed(groups):
        for w in part_words:
            if case == "nomn" or w in {"тысяча", "тысячи", "тысяч"} or w.startswith(("миллион", "миллиард")):
                words.append(w)
            else:
                words.append(_inflect_numeral(w, case, part_gender))
    return " ".join(words)


def _inflect_numeral(word: str, case: str, gender: str) -> str:
    if word in ("один", "одна", "одно"):
        base = {"femn": "одна", "neut": "одно"}.get(gender, "один")
        m = morph()
        if m is not None:
            for p in m.parse(base):
                if p.normal_form == "один":
                    form = p.inflect({case, gender if gender in ("masc", "femn", "neut") else "masc"})
                    if form is not None:
                        return form.word
        return word
    if word in ("два", "две"):
        return {"gent": "двух", "datv": "двум", "ablt": "двумя", "loct": "двух"}.get(case, word)
    return _inflect(word, {case})


def _agree_nomn(lemma: str, n: int) -> str:
    m = morph()
    if m is None:
        return lemma
    p = m.parse(lemma)[0]
    form = p.make_agree_with_number(n)
    return form.word if form is not None else lemma


def unit_form(lemma: str, n: int | None, case: str = "nomn") -> str:
    """The unit noun for a count: (градус, 21) → «градус», (градус, 5, gent) → «градусов».

    ``n`` None = a fraction: genitive singular («2,5 процента»).
    """
    m = morph()
    if m is None:
        return lemma
    p = m.parse(lemma)[0]
    if n is None:
        form = p.inflect({"gent", "sing"})
    elif case == "nomn":
        form = p.make_agree_with_number(n)
    else:
        form = p.inflect({case, "sing" if _plural_form(n) == "one" else "plur"})
    return form.word if form is not None else lemma


def _gender(lemma: str) -> str:
    m = morph()
    if m is None:
        return "masc"
    tag = m.parse(lemma)[0].tag
    return "femn" if "femn" in tag else ("neut" if "neut" in tag else "masc")


# --- units ---------------------------------------------------------------------

#: written unit -> (noun that agrees with the number, words after it)
_SYMBOL_UNITS: list[tuple[str, tuple[str, str]]] = [
    (r"°\s?[CС]\b", ("градус", "")),
    (r"°\s?F\b", ("градус", " по Фаренгейту")),
    (r"°", ("градус", "")),
    (r"%", ("процент", "")),
    (r"км/ч\b", ("километр", " в час")),
    (r"м/с\b", ("метр", " в секунду")),
    (r"мм\s?рт\.?\s?ст\.?", ("миллиметр", " ртутного столба")),
    (r"гПа\b", ("гектопаскаль", "")),
    (r"км\b", ("километр", "")),
    (r"мм\b", ("миллиметр", "")),
    (r"см\b", ("сантиметр", "")),
    (r"м\b(?!/)", ("метр", "")),
    (r"кг\b", ("килограмм", "")),
    (r"руб\.?(?=\W|$)", ("рубль", "")),
    (r"₽", ("рубль", "")),
    (r"\$", ("доллар", "")),
    (r"€", ("евро", "")),
    (r"мин\.?(?=\W|$)", ("минута", "")),
    (r"сек\.?(?=\W|$)", ("секунда", "")),
    (r"ч\.?(?=\W|$)", ("час", "")),
]

#: unit words the LLM may write itself, possibly in the wrong form («11 градус»)
_WORD_UNITS = ["градус", "процент", "рубль", "доллар", "евро", "километр", "метр", "миллиметр",
               "сантиметр", "килограмм", "минута", "секунда", "час", "гектопаскаль"]
_WORD_UNIT_RE = re.compile(r"(градус|процент|рубл|доллар|евро|километр|метр|миллиметр|сантиметр|"
                           r"килограмм|минут|секунд|час|гектопаскал)[а-яё]*", re.IGNORECASE)

_NUM = r"\d{1,3}(?:[ \u00a0]\d{3})+(?![\d])|\d+"
_SIGN = r"(?:(?<![\w\d.,])([+\-−]))?"
_FRACTION = r"(?:[.,](\d+))?"


def _parse_int(text: str) -> int:
    return int(re.sub(r"[ \u00a0]", "", text))


def _prep_case(before: str) -> str:
    m = re.search(r"([а-яё]+)\s*$", before.lower())
    return _PREP_CASE.get(m.group(1), "nomn") if m else "nomn"


def _say(sign: str, whole: str, frac: str | None, lemma: str, tail: str, case: str) -> str:
    n = _parse_int(whole)
    words = []
    if sign in ("-", "−"):
        words.append("минус")
    elif sign == "+":
        words.append("плюс")
    gender = _gender(lemma)
    if n >= 10**12:
        return f"{sign}{whole}{',' + frac if frac else ''} {unit_form(lemma, None)}{tail}"
    if frac and frac.rstrip("0") == "5":
        # «одиннадцать с половиной градусов»: the unit follows «половиной»
        words.append(number_words(n, case, gender) + " с половиной")
        words.append(unit_form(lemma, 5, "nomn" if case == "nomn" else case))
    elif frac and frac.strip("0"):
        words.append(f"{n},{frac}")  # rare in speech: digits, the unit in genitive singular
        words.append(unit_form(lemma, None))
    else:
        words.append(number_words(n, case, gender))
        words.append(unit_form(lemma, n, case))
    return " ".join(words) + tail


def _kept_period(m: re.Match[str]) -> str:
    """«100 руб.» at the end of a sentence: the dot was the abbreviation's and the sentence's."""
    if m.group(0).endswith(".") and re.match(r"\s*($|[A-ZА-ЯЁ])", m.string[m.end():]):
        return "."
    return ""


def _unit_lemma(unit: str) -> str | None:
    for pattern, (lemma, _tail) in _SYMBOL_UNITS:
        if re.fullmatch(pattern, unit):
            return lemma
    m = morph()
    if m is not None and _WORD_UNIT_RE.fullmatch(unit):
        lemma = m.parse(unit.lower())[0].normal_form
        if lemma in _WORD_UNITS:
            return lemma
    return None


def _from_to(text: str) -> str:
    """«от 21 до 25 градусов»: the first number has no unit of its own."""
    pattern = re.compile(rf"\b([Оо]т)\s([+\-−]?)({_NUM})\s(до\s[+\-−]?(?:{_NUM})(?:[.,]\d+)?\s?)"
                         r"(°\s?[CСF]?|%|[а-яА-ЯёЁ/.]+)")

    def repl(m: re.Match[str]) -> str:
        lemma = _unit_lemma(m.group(5).rstrip("."))
        if lemma is None or _parse_int(m.group(3)) >= 10**12:
            return m.group(0)
        sign = {"+": "плюс ", "-": "минус ", "−": "минус "}.get(m.group(2), "")
        first = number_words(_parse_int(m.group(3)), "gent", _gender(lemma))
        return f"{m.group(1)} {sign}{first} {m.group(4)}{m.group(5)}"

    return pattern.sub(repl, text)


def _symbol_units(text: str) -> str:
    for pattern, (lemma, tail) in _SYMBOL_UNITS:
        # range: «10–12°», «от 10 до 12 °C» is handled by the single rule twice
        range_re = re.compile(rf"(?<![\w\d.,])({_NUM})\s?[-–—]\s?({_NUM})\s?{pattern}")

        def repl_range(m: re.Match[str], lemma: str = lemma, tail: str = tail) -> str:
            a, b = _parse_int(m.group(1)), _parse_int(m.group(2))
            if a >= 10**12 or b >= 10**12:
                return m.group(0)
            return (f"от {number_words(a, 'gent', _gender(lemma))} до {number_words(b, 'gent', _gender(lemma))} "
                    f"{unit_form(lemma, b, 'gent')}{tail}")

        text = range_re.sub(repl_range, text)
        if lemma in ("доллар", "евро", "рубль"):  # «$5», «€10»
            prefix_re = re.compile(rf"{pattern}\s?({_NUM}){_FRACTION}")
            text = prefix_re.sub(lambda m, lemma=lemma: _say("", m.group(1), m.group(2), lemma, "",
                                                            _prep_case(m.string[:m.start()])), text)
        single_re = re.compile(rf"{_SIGN}({_NUM}){_FRACTION}\s?{pattern}")

        def repl(m: re.Match[str], lemma: str = lemma, tail: str = tail) -> str:
            said = _say(m.group(1) or "", m.group(2), m.group(3), lemma, tail, _prep_case(m.string[:m.start()]))
            return said + _kept_period(m)

        text = single_re.sub(repl, text)
    return text


def _word_units(text: str) -> str:
    """«11 градус» → «одиннадцать градусов» (the LLM wrote the unit as a word)."""
    pattern = re.compile(rf"{_SIGN}({_NUM}){_FRACTION}\s({_WORD_UNIT_RE.pattern})", re.IGNORECASE)
    m_ = morph()

    def repl(m: re.Match[str]) -> str:
        word = m.group(4)
        lemma = m_.parse(word.lower())[0].normal_form if m_ is not None else ""
        if lemma not in _WORD_UNITS:
            return m.group(0)
        case = _prep_case(m.string[:m.start()])
        tags = m_.parse(word.lower())[0].tag
        if case == "nomn" and not ({"nomn", "gent", "accs"} & set(str(tags).replace(" ", ",").split(","))):
            return m.group(0)  # «к 5 часам»-like forms we did not predict: leave them
        return _say(m.group(1) or "", m.group(2), m.group(3), lemma, "", case)

    return pattern.sub(repl, text)


_ABBREVIATIONS = [
    (r"\bт\.\s?е\.", "то есть"),
    (r"\bт\.\s?к\.", "так как"),
    (r"\bи\s?т\.\s?д\.", "и так далее"),
    (r"\bи\s?т\.\s?п\.", "и тому подобное"),
    (r"\bнапр\.", "например"),
    (r"\bт\.\s?н\.", "так называемый"),
    (r"№\s?", "номер "),
    (r"\s*(?:→|->|=>)\s*", " — "),
    (r"https?://\S+", "ссылка"),
]


def normalize_for_speech(text: str) -> str:
    """Spoken form of a Russian or Spanish text (anything else is unchanged)."""
    if text and language() == "es" and not re.search(r"[а-яё]", text, re.IGNORECASE):
        try:
            return speech_es.normalize(text)
        except Exception:  # never lose the answer because of a normalizer bug
            logger.warning("speech normalization failed", exc_info=True)
            return text
    if not text or not re.search(r"[а-яё]", text, re.IGNORECASE) or morph() is None:
        return text
    try:
        for pattern, words in _ABBREVIATIONS:
            text = re.sub(pattern, words, text, flags=re.IGNORECASE)
        text = _from_to(text)
        text = _symbol_units(text)
        text = _word_units(text)
    except Exception:  # never lose the answer because of a normalizer bug
        logger.warning("speech normalization failed", exc_info=True)
    return text


# --- names ---------------------------------------------------------------------

_PERSON = {"Name", "Surn", "Patr"}


def inflect_name(name: str, case: str = "datv") -> str | None:
    """«Матвей Иванов» → «Матвею Иванову»; None if it does not look like a person's name."""
    m = morph()
    if m is None:
        return None
    tokens = name.split()
    if not tokens or not all(re.fullmatch(r"[А-ЯЁа-яё-]+", t) for t in tokens):
        return None
    first = [p for p in m.parse(tokens[0]) if "nomn" in p.tag and (_PERSON & p.tag.grammemes or "anim" in p.tag)]
    if not first:
        return None
    gender = "femn" if "femn" in first[0].tag else "masc"
    out: list[str] = []
    for token in tokens:
        parses = [p for p in m.parse(token) if "nomn" in p.tag and "sing" in p.tag
                  and (_PERSON & p.tag.grammemes or "anim" in p.tag)]
        parses.sort(key=lambda p: (gender not in p.tag and "ms-f" not in p.tag,))
        form = parses[0].inflect({case}) if parses else None
        if form is None:
            return None
        word = form.word
        out.append(word[:1].upper() + word[1:] if token[:1].isupper() else word)
    return " ".join(out)


def to_whom(name: str, kind: str = "user") -> str:
    """Dative for «Отправляем …»: «Матвею», «в чат «Работа»», «контакту «Alex Smith»»."""
    clean = re.sub(r"[^\w\s@.'-]", "", name, flags=re.UNICODE).strip() or name.strip()
    if language() == "es":
        return speech_es.to_whom(clean, kind)
    if kind in ("group", "channel"):
        return f"в чат «{clean}»"
    if clean == "Избранное":
        return "в «Избранное»"
    if clean.startswith("@") or not re.search(r"[А-ЯЁа-яё]", clean):
        return clean  # Latin names and @handles are said as they are
    return inflect_name(clean, "datv") or f"контакту «{clean}»"


def name_keys(word: str) -> set[str]:
    """Spellings that identify a name word in any case: «Андрею» → {андрею, андрей}."""
    w = word.lower().replace("ё", "е")
    keys = {w}
    m = morph()
    if m is not None and re.fullmatch(r"[а-яе-]+", w):
        for p in m.parse(w):
            if _PERSON & p.tag.grammemes or "anim" in p.tag:
                keys.add(p.normal_form.replace("ё", "е"))
    return keys


def nominative_name(name: str) -> str:
    """«Андрею» → «Андрей», «Ане Ивановой» → «Аня Иванова»; anything unclear stays as written."""
    m = morph()
    tokens = name.split()
    if m is None or not tokens or not all(re.fullmatch(r"[А-ЯЁа-яё-]+", t) for t in tokens):
        return name.strip()
    out = []
    for token in tokens:
        parses = [p for p in m.parse(token) if _PERSON & p.tag.grammemes]
        if not parses or any("nomn" in p.tag for p in parses):
            out.append(token)
            continue
        form = parses[0].inflect({"nomn", "sing"})
        if form is None:
            out.append(token)
            continue
        word = form.word
        out.append(word[:1].upper() + word[1:] if token[:1].isupper() else word)
    return " ".join(out)
