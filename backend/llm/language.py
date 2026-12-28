"""Which language a text is in, which level the owner has in it, and which language to write in.

These are word lists, not a language model. They know seven languages, need a few common words
to tell one, and read a level only where it stands on the same line as the language's name.
"""

from __future__ import annotations

import re
import unicodedata

NAMES = {
    "en": "English",
    "fr": "French",
    "de": "German",
    "es": "Spanish",
    "it": "Italian",
    "nl": "Dutch",
    "pt": "Portuguese",
}
B2 = 4

# Words that are common in one language and rare in the others.
_COMMON = {
    "en": "the and of to in is for with that this you your are have will we our on as be at an or "
    "from by not which their has can about please",
    "fr": "le la les des et du de un une est pour dans avec que qui sur au aux vous votre vos nous "
    "notre nos ce cette ces sont par plus ou je mon ma mes en pas etre avez",
    "de": "der die das und ist fur mit den dem ein eine einen zu von auf nicht sie wir ihre ihr "
    "unser unsere im als auch oder bei werden sind ich bitte uber",
    "es": "el la los las de y en que para con una un es por su sus nuestro nuestra como mas o al "
    "del se le lo usted estamos tiene",
    "it": "il lo la gli le di e che per con una un in del della dei delle sono nostro nostra piu "
    "come anche o al alla si non",
    "nl": "de het een en van voor met op is dat die niet je jouw wij onze ons aan bij als ook of "
    "zijn wordt naar om te",
    "pt": "o a os as de e em que para com uma um do da dos das por nao mais como ou ao se sua seu "
    "nossa nosso voce esta",
}
_WORDS = {code: frozenset(words.split()) for code, words in _COMMON.items()}

# How each language is called in the languages a CV is usually written in.
_CALLED = {
    "en": r"english|anglais|englisch|ingles|inglese|engels",
    "fr": r"french|francais|franzosisch|frances|francese|frans",
    "de": r"german|allemand|deutsch|aleman|tedesco|duits",
    "es": r"spanish|espagnol|spanisch|espanol|spagnolo|spaans",
    "it": r"italian|italien|italienisch|italiano",
    "nl": r"dutch|neerlandais|niederlandisch|nederlands|holandes",
    "pt": r"portuguese|portugais|portugiesisch|portugues",
}
_LEVELS = [
    (
        6,
        r"c2|native|mother tongue|first language|maternelle|natale|muttersprach\w*|bilingu\w*|"
        r"madrelingua|materna|moedertaal",
    ),
    (
        5,
        r"c1|fluent|fluently|courant|couramment|fliessend|verhandlungssicher|fluido|fluente|"
        r"vloeiend|proficient|full professional",
    ),
    (
        4,
        r"b2|upper[- ]intermediate|advanced|avance|fortgeschritten\w*|professional working|"
        r"professionnel|avanzado|avanzato|independent user",
    ),
    (3, r"b1|intermediate|intermediaire|mittelstufe|intermedio|working knowledge|limited working"),
    (2, r"a2|elementary|elementaire|scolaire|grundkenntnisse|basique|basic|basico|notions?"),
    (1, r"a1|beginner|debutant\w*|anfanger\w*|principiante"),
]
_LEVEL = re.compile("|".join(f"(?P<l{level}>{words})" for level, words in _LEVELS))


def _plain(text: str) -> str:
    text = unicodedata.normalize("NFKD", text.casefold().replace("ß", "ss"))
    return "".join(c for c in text if not unicodedata.combining(c))


def scores(text: str) -> dict[str, int]:
    """How many common words of each language the text holds."""
    words = re.findall(r"[^\W\d_]+", _plain(text))
    return {code: sum(word in known for word in words) for code, known in _WORDS.items()}


def detect(text: str) -> str | None:
    """The language of a text, or None when its common words do not tell.

    It needs at least three common words of one language, and half as many again as of the
    next one. A list of skills or a title has none, and is in no language for this function.
    """
    found = sorted(scores(text).items(), key=lambda item: item[1], reverse=True)
    (best, most), (_, second) = found[0], found[1]
    return best if most >= 3 and most >= 1.5 * second else None


def levels(*texts: str) -> dict[str, int]:
    """The level stated for each language, 1 (A1) to 6 (C2 or native); the highest one stated.

    A level counts only on the same line as the name of the language, after it or before it.
    """
    found: dict[str, int] = {}
    for text in texts:
        for line in re.split(r"[\n;•|]|\\\\|\\item\b", _plain(text or "")):
            names = [
                (match.start(), match.end(), code)
                for code, words in _CALLED.items()
                for match in re.finditer(rf"\b(?:{words})\b", line)
            ]
            for index, (start, end, code) in enumerate(sorted(names)):
                ordered = sorted(names)
                after = line[end : ordered[index + 1][0] if index + 1 < len(ordered) else len(line)]
                before = line[ordered[index - 1][1] if index else 0 : start]
                # "English (C1), French (B1)": the level after the name is its own.
                match = _LEVEL.search(after[:60]) or (
                    _LEVEL.search(before[-40:]) if index == 0 else None
                )
                if match:
                    level = int(match.lastgroup[1:])  # type: ignore[index]
                    found[code] = max(found.get(code, 0), level)
    return found


def choose(
    posting: str | None, known: dict[str, int], cv: str | None, *, below_b2: bool = False
) -> tuple[str | None, bool]:
    """The language to write in, and whether to keep the wording simple.

    *posting* is the language of the form, *known* the owner's stated levels, *cv* the language
    of the CV. The posting's language is used when its level is B2 or higher, or when the CV is
    written in it and no level is stated. Below B2 the text is in English when that is B2 or
    higher or the CV is in English, else in the CV's language, and it is kept simple.
    ``below_b2`` is the owner's choice to write in the posting's language anyway.
    None means: the language of the question, as before, because nothing tells otherwise.
    """
    if posting is None:
        return None, False
    level = known.get(posting, B2 if cv == posting else None)
    if level is not None and level >= B2:
        return posting, False
    if below_b2:
        return posting, True
    if level is None and not known and cv is None:
        return None, False  # Nothing is stored about languages: nothing to decide with.
    if posting != "en" and (known.get("en", 0) >= B2 or cv == "en"):
        return "en", True
    if cv is not None and cv != posting:
        return cv, True
    best = max(known, key=lambda code: known[code], default=None)
    if best is not None and best != posting and known[best] >= B2:
        return best, True
    return posting, True
