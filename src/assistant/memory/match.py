"""Meaning-aware matching of long-term memory entries (offline, no LLM).

``LIKE '%город%'`` never finds «Пользователь живёт в Севилье». Here words are
reduced to dictionary forms (pymorphy3 when installed) and a few everyday
topics - where the user lives, name, age, job... - share one marker, so
«город», «адрес», «где я живу» and «живёт в …» all meet at ``@place``.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache

#: Topic marker -> dictionary forms that mean it.
TOPICS: dict[str, frozenset[str]] = {
    "@place": frozenset("""жить проживать проживание город адрес локация местоположение место страна находиться
        местонахождение переехать поселиться посёлок поселок деревня откуда где city town country location address
        live lives living home
        vivir vivo vive vives viviendo ciudad pueblo pais direccion lugar residir resido reside residencia
        domicilio donde mudarse casa""".split()),
    "@name": frozenset("""звать имя фамилия name called nombre apellido llamarse llama llamo llamas""".split()),
    "@age": frozenset("""возраст родиться рождение birthday age born edad cumpleaños cumpleanos nacer nacio nacimiento""".split()),
    "@job": frozenset("""работать работа профессия должность трудиться специальность job work works profession
        trabajar trabajo trabaja trabajas profesion empleo puesto""".split()),
    "@study": frozenset("""учиться университет школа институт учёба учеба студент study studies student school
        estudiar estudio estudia estudias universidad escuela instituto estudiante carrera""".split()),
    "@language": frozenset("""язык говорить language speak speaks idioma lengua hablar habla hablas hablo""".split()),
}
_TOPIC_OF = {word: topic for topic, words in TOPICS.items() for word in words}

#: Words that carry no meaning of their own in a short fact.
_FILLER = frozenset("""пользователь юзер он она его её ее я мой мы свой это этот быть являться в во на из с со у и
    а но по к о об от до за для же ли как что который какой user users the a an is are in at of and to his her their
    he she my i me посмотреть память найти узнать помнить знать сказать запомнить который-то сейчас
    usuario usuaria el la los las un una es son esta estar en del de al su sus mi mis tu tus yo que cual quien
    como con para por se le lo buscar saber recordar ahora""".split())
_NEGATION = frozenset(("не", "нет", "ни", "not", "no", "never", "without", "без", "nunca", "sin"))
_WORD = re.compile(r"[\w@.+-]*\w", re.U)


@lru_cache(maxsize=4096)
def lemma(word: str) -> str:
    word = word.lower()
    if re.search(r"[áéíóúü]", word):  # «dirección» = «direccion»; Cyrillic letters stay
        word = word.translate(str.maketrans("áéíóúü", "aeiouu"))
    if re.fullmatch(r"[а-яё-]+", word):
        from assistant.voice.speech_text import morph

        analyzer = morph()
        if analyzer is not None:
            word = analyzer.parse(word)[0].normal_form
        elif len(word) > 5:
            word = word[: max(4, len(word) - 2)]
    return word.replace("ё", "е") if word not in _TOPIC_OF else word


@dataclass(frozen=True)
class Meaning:
    words: frozenset[str]
    topics: frozenset[str]
    negated: bool = False
    about_user: bool = False


def meaning(text: str) -> Meaning:
    words: set[str] = set()
    topics: set[str] = set()
    negated = about_user = False
    for raw in _WORD.findall(text or ""):
        low = raw.lower()
        base = lemma(low)
        if low in _NEGATION:
            negated = True
        elif base in _TOPIC_OF or low in _TOPIC_OF:
            topics.add(_TOPIC_OF.get(base) or _TOPIC_OF[low])
        elif base in _FILLER or low in _FILLER:
            about_user = about_user or base in ("пользователь", "user", "users", "я", "мой", "usuario", "usuaria", "yo", "mi")
        elif len(low) > 1:
            words.add(base)
    return Meaning(frozenset(words), frozenset(topics), negated, about_user)


def score(query: Meaning, entry: Meaning) -> float:
    """0 = unrelated; a shared word weighs more than a shared topic."""
    return 2.0 * len(query.words & entry.words) + 1.5 * len(query.topics & entry.topics)


def same_fact(a: Meaning, b: Meaning) -> bool:
    """The same statement in other words («живёт в X» = «город: X»)."""
    return (bool(a.words) and a.words == b.words and a.topics == b.topics and a.negated == b.negated)


def related_fact(a: Meaning, b: Meaning) -> bool:
    """Probably about the same thing: refine, contradict or repeat each other."""
    if a.topics & b.topics & {"@place", "@name", "@age", "@job"} and a.about_user and b.about_user:
        return True
    common = len(a.words & b.words)
    return common > 0 and common / max(1, min(len(a.words), len(b.words))) >= 0.6 and len(a.words | b.words) <= 12


_CAPITALIZED = re.compile(r"[A-ZА-ЯЁÁÉÍÓÚÑ][\w'’-]*(?:[ -](?:de |del |la |el )*[A-ZА-ЯЁÁÉÍÓÚÑ][\w'’-]*)*", re.U)
_LIVES_IN = re.compile(r"(?:жив[её]\w*|прожива\w*|наход\w*|переехал\w*|lives?|living|based|viv[eoi]\w*|resid\w+)\s+(?:в|во|на|in|at|en)\s+", re.I)
_CITY_IS = re.compile(r"(?:город|city|ciudad|локация|location|местоположение|адрес)[^:—–\n-]*[:—–-]\s*", re.I)


def city_in(text: str) -> list[str]:
    """City named in «Пользователь живёт в Севилье (Испания)»: spellings to try, best first."""
    m = _LIVES_IN.search(text) or _CITY_IS.search(text)
    if m is None:
        return []
    name = _CAPITALIZED.match(text, m.end())
    if name is None:
        return []
    raw = name.group(0)
    out = []
    if " " not in raw and "-" not in raw and re.match(r"[А-ЯЁ]", raw):
        from assistant.voice.speech_text import morph

        analyzer = morph()
        if analyzer is not None:  # «в Москве» -> «Москва»
            best = next((p for p in analyzer.parse(raw) if "Geox" in p.tag), None)
            if best is not None:
                out.append(best.normal_form.capitalize())
    out.append(raw)
    return list(dict.fromkeys(out))
