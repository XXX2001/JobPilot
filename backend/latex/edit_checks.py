# pyright: reportPrivateUsage=false
"""Checks on one edit of a CV that code can make without a model.

They look at words, not at meaning, and their limits are stated with each one. An edit that
passes them is not proven true: it only does none of the things these checks can see.
"""

from __future__ import annotations

import re
import unicodedata
from itertools import pairwise

from backend.llm import language

# A CV says what its owner has done. What is missing, and the wish to learn it, belongs to the
# letter. Only these wordings are known, in English, French, German and Spanish.
_GAP = re.compile(
    r"\b(?:motivated to|motivation to|eager to|keen to|willing to learn|wish(?:es|ing)? to "
    r"(?:learn|develop|acquire)|looking to (?:learn|develop|grow|acquire)|ready to learn|"
    r"currently learning|in the process of learning|"
    r"motive\w* (?:a|pour|de|par) (?:developper|apprendre|acquerir|me former)|"
    r"desireu\w+ d[e']|souhait\w* (?:developper|apprendre|acquerir|me former)|"
    r"envie d'apprendre|volonte d'apprendre|en cours d'apprentissage|pret\w* a apprendre|"
    r"motiviert,? \w+ zu|lernbereit|bereit,? \w+ zu (?:lernen|erlernen)|"
    r"motivad\w+ (?:para|por) (?:aprender|desarrollar)|dispuest\w+ a aprender)\b"
)

# Words that an edit may add although the CV does not hold them: they state no fact.
_PLAIN = frozenset(
    "experience experienced skills skilled strong solid background professional focus focused "
    "including years expertise knowledge proficient practical hands field fields work working "
    "expérience expériences compétences compétence solide solides professionnel professionnelle "
    "notamment connaissances maîtrise pratique domaine domaines travail années ans "
    "erfahrung kenntnisse fundierte praktische bereich experiencia conocimientos sólida".split()
)


def _fold(text: str) -> str:
    text = unicodedata.normalize("NFKD", text.casefold())
    return "".join(c for c in text if not unicodedata.combining(c))


def plain_text(tex: str) -> str:
    """LaTeX source without its commands, so that only the words it shows are compared."""
    return re.sub(r"\\[a-zA-Z@]+\*?|[{}\[\]$&~^_%\\]", " ", tex)


def shown_text(tex: str) -> str:
    """What a reader of the CV sees: the body, without comments and without commands.

    The preamble holds numbers and words that are no fact of the owner ("11pt", "a4paper").
    """
    body = tex.split(r"\begin{document}", 1)[-1]
    body = re.sub(r"(?<!\\)%[^\n]*", " ", body)
    return plain_text(body)


def _words(text: str) -> list[str]:
    return re.findall(r"[^\W\d_]{3,}", _fold(plain_text(text)))


_TOKEN = re.compile(r"[^\W_]+(?:[.,]\d+)*")


def _tokens(text: str) -> list[str]:
    return _TOKEN.findall(plain_text(text))


def _short_names(tokens: list[str]) -> set[str]:
    """Names such as "R", "Go" or "QA": one or two letters that begin with a capital."""
    return {t for t in tokens if len(t) <= 2 and t.isalpha() and t[0].isupper()}


def _pairs(tokens: list[str]) -> set[tuple[str, str]]:
    folded = [_fold(t) for t in tokens]
    return set(pairwise(folded))


def _stem(word: str) -> str:
    """Enough of a word to see that "tests", "testing" and "tested" are one word."""
    return word[: max(4, len(word) - 3)] if len(word) > 4 else word


_COMMON = frozenset(word for words in language._WORDS.values() for word in words)
_PLAIN_STEMS = frozenset(_stem(_fold(word)) for word in _PLAIN)


def gap_statement(text: str) -> str:
    """The wording by which an edit states a gap or a wish to learn, or ''."""
    match = _GAP.search(_fold(plain_text(text)))
    return match.group(0) if match else ""


def other_language(cv_language: str | None, original: str, replacement: str) -> str:
    """The language an edit is in when it is not the CV's, or ''.

    Whole text: the language of the new text, when its common words tell one. Single words:
    in an English CV, a new word with an accented letter (the model wrote "titrimétrie" there).
    A foreign word without an accent in a list of skills is not seen.
    """
    if cv_language is None:
        return ""
    found = language.detect(plain_text(replacement))
    if found is not None and found != cv_language:
        return language.NAMES[found]
    if cv_language == "en":
        old = set(re.findall(r"[^\W\d_]+", plain_text(original).casefold()))
        for word in re.findall(r"[^\W\d_]+", plain_text(replacement).casefold()):
            if word not in old and any(ord(c) > 127 for c in word):
                return "another language"
    return ""


def new_terms(cv_tex: str, replacement: str, extra: str = "", original: str | None = None
              ) -> list[str]:
    """Words, numbers and short names of an edit that the CV does not hold.

    A word counts as held when the text that the CV shows (or *extra*, the owner's own facts)
    has a word with the same beginning ("tests" for "testing"); the preamble and comments do not
    count. Common words of a language and a short list of words that state no fact are left
    out. A short capital name such as "R" or "QA" must stand in that text, written the same way.
    A number or a level such as "C1" must stand in *original*, the text that the edit replaces,
    or beside the same word as in the CV ("ISO 17025"): "4 years" cannot become "11 years"
    because an 11 stands elsewhere. A false claim made only of the CV's own words is not seen.
    """
    known_text = f"{shown_text(cv_tex)}\n{extra}"
    known = {_stem(word) for word in _words(known_text)}
    found: list[str] = []
    for word in _words(replacement):
        stem = _stem(word)
        if word in _COMMON or stem in known or stem in _PLAIN_STEMS or word in found:
            continue
        found.append(word)
    known_tokens, tokens = _tokens(known_text), _tokens(replacement)
    for name in sorted(_short_names(tokens) - _short_names(known_tokens)):
        if name.casefold() not in _COMMON and name not in found:
            found.append(name)
    here = set(_tokens(known_text if original is None else original))
    pairs = _pairs(known_tokens)
    for index, token in enumerate(tokens):
        if not any(c.isdigit() for c in token) or token in here or token in found:
            continue
        before = _fold(tokens[index - 1]) if index else None
        after = _fold(tokens[index + 1]) if index + 1 < len(tokens) else None
        if (before, _fold(token)) in pairs or (_fold(token), after) in pairs:
            continue
        found.append(token)
    return found
