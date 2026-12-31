# backend/matching/gazetteer.py
"""Curated bilingual skill gazetteer: exact/alias lookup over accent-folded tokens.

Text is tokenised on word boundaries and looked up n-gram by n-gram, longest alias
first, so a skill never matches inside a longer word ("Go" in "going", "C" in "CDI").
No embeddings, no LLM, no network.
"""

from __future__ import annotations

import hashlib
import logging
import re
import unicodedata
from collections.abc import Iterable
from pathlib import Path
from typing import NamedTuple

SKILLS_PATH = Path(__file__).resolve().parent / "data" / "skills.txt"


def _read_skills(path: Path) -> bytes:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        logging.getLogger(__name__).warning(
            "Skills file %s missing; using an empty skills vocabulary", path
        )
        return b""


def file_version(path: Path) -> str:
    """First 12 hex chars of the file's sha256."""
    return hashlib.sha256(_read_skills(path)).hexdigest()[:12]


GAZETTEER_VERSION: str = file_version(SKILLS_PATH)


class Mention(NamedTuple):
    skill: str  # canonical name
    start: int  # character span in the original text
    end: int


def fold(text: str) -> str:
    """NFKD, strip accents, lowercase."""
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(c for c in decomposed if not unicodedata.combining(c)).lower()


_INCLUSIVE = re.compile(
    r"([^\W\d_]{3,})"
    r"(?:[-.]?\((?:[-.]?(?:euse|trice|rice|enne|ere|ère|fe|ve|se|ne|e)s?\)s?)"
    r"|[-.·•‧](?:euse|trice|rice|nes|ère|ne|se|es|e)(?![^\W_]))",
    re.IGNORECASE,
)


def plain_title(title: str) -> str:
    """Drop French gender-inclusive endings, keeping case and accents."""
    return _INCLUSIVE.sub(r"\1", title)


def _strip_accents(text: str) -> tuple[str, list[int] | None]:
    """Accent-stripped text (case kept) and, per output char, its index in ``text``.

    The index map is ``None`` when the text is ASCII (output == input).
    """
    if text.isascii():
        return text, None
    out: list[str] = []
    index: list[int] = []
    for i, ch in enumerate(text):
        if ch < "\x80":
            out.append(ch)
            index.append(i)
            continue
        for d in unicodedata.normalize("NFKD", ch):
            if not unicodedata.combining(d):
                out.append(d)
                index.append(i)
    return "".join(out), index


# Blanked before tokenising, on accent-stripped text. French elisions ("C'est",
# "d'Airflow") and "R&D" would otherwise leave a lone C, D or R; the rest is business
# jargon and ordinary phrases that spell a case-sensitive skill name.
# ponytail: a phrase list, not grammar. "Go" as a capitalised verb in any other phrase
# still matches; require a second @lang skill in the clause if that shows up at scale.
_NOISE = re.compile(
    r"\b(?:c|d|l|j|n|m|s|t|qu|jusqu|lorsqu|puisqu)['’]|\bR\s?&\s?D\b"
    r"|\bgo[- ]to[- ]market\b|\bgo[- /]?live\b|\b(?:go[- /])?no[- /]go\b"
    r"|\bgo (?:deep(?:er)?|above|beyond|further|ahead)\b"
    # "Series C", "Catégorie C", "note R"
    r"|\b(?:series?|categor(?:ie|y)|classe|grade|note) [a-z]\b(?![+#])"
    r"|\btableaux? de bord\b|\bspring (?:19|20)\d\d\b"
    # A person's initial ("R. Dupont", "; C. Martin"), only where a sentence cannot
    # end: at the start of a line or after a semicolon.
    r"|(?-i:(?:^|(?<=;)|(?<=; ))[A-Z]\.(?=\s+[A-Z][a-z]))",
    re.IGNORECASE | re.MULTILINE,
)
# A case-sensitive one-token name glued to its neighbour is part of a compound:
# "C-level", "Go-getter", "G&C", "Objective-C", "R-squared".
_GLUE = re.compile(r"[-&]")
# A token is a run of letters/digits, with inner dots (node.js), a leading dot (.net)
# and trailing + or # (c++, c#). Everything else separates ("ci/cd" -> ci, cd).
_TOKEN = re.compile(r"(?<![^\W_])\.?[^\W_]+(?:\.[^\W_]+)*[+#]*")


def _blank(match: re.Match[str]) -> str:
    return " " * len(match.group())


def _tokens(stripped: str) -> list[tuple[str, int, int]]:
    """(token, start, end) over accent-stripped text, original case."""
    return [(m.group(), m.start(), m.end()) for m in _TOKEN.finditer(_NOISE.sub(_blank, stripped))]


def _key(alias: str) -> tuple[str, ...]:
    return tuple(tok for tok, _, _ in _tokens(_strip_accents(alias)[0]))


def _parse(text: str) -> tuple[list[tuple[str, str, bool]], dict[str, str]]:
    """(canonical, alias, case_sensitive) entries and canonical -> family of a skill file."""
    entries: list[tuple[str, str, bool]] = []
    families: dict[str, str] = {}
    family: str | None = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("@"):
            family = line[1:].strip()
            continue
        parts = [p.strip() for p in line.split("|")]
        canon = parts[0].lstrip("!").lower()
        if family:
            families[canon] = family
        entries += [(canon, p.lstrip("!"), p.startswith("!")) for p in parts if p]
    return entries, families


def check_skill_lines(text: str) -> int:
    """Number of skill lines in an owner-supplied file; ValueError naming the first bad line."""
    count = 0
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line[0] in "#@":
            continue
        if not all(_key(part.strip().lstrip("!")) for part in line.split("|")):
            raise ValueError(f"line {number}: empty skill or alias in {line!r}")
        count += 1
    return count


class Gazetteer:
    def __init__(
        self, entries: Iterable[tuple[str, str, bool]], families: dict[str, str] | None = None
    ) -> None:
        """entries: (canonical, alias, case_sensitive). The first claim on an alias wins."""
        self._ci: dict[tuple[str, ...], str] = {}
        self._cs: dict[tuple[str, ...], str] = {}
        self._families = families or {}
        # Canonical names of the owner's keywords :meth:`load` added as skills of their own.
        self.extra_skills: frozenset[str] = frozenset()
        # Canonical skills the owner's my_skills file lists; empty without one.
        self.owner_skills: frozenset[str] = frozenset()
        for canon, alias, case_sensitive in entries:
            key = _key(alias)
            if not key:
                continue
            if case_sensitive:
                self._cs.setdefault(key, canon)
            else:
                self._ci.setdefault(tuple(t.lower() for t in key), canon)
        self._max_len = max((len(k) for k in (*self._ci, *self._cs)), default=0)

    @classmethod
    def load(
        cls, extra_terms: Iterable[str] = (), *, path: Path = SKILLS_PATH, my_skills: str = ""
    ) -> Gazetteer:
        """The vocabulary at ``path``, the owner's ``my_skills`` lines (same format), plus
        ``extra_terms`` (the owner's search keywords).

        An extra term becomes a skill of its own when the curated list finds nothing in
        it, so a profession the list does not cover still counts. A keyword that contains
        a curated skill ("Python Developer", "Ingénieur Robotique") is a job title, not a
        skill: as an alias it would win the longest match and hide the skill inside it.
        """
        entries, families = _parse(_read_skills(path).decode("utf-8"))
        # The owner's own file comes second: the first claim on an alias wins, so an
        # alias the vocabulary knows resolves to the vocabulary's skill.
        mine, my_families = _parse(my_skills)
        entries += mine
        families = my_families | families
        gazetteer = cls(entries, families)
        case_sensitive_lowered = {tuple(t.lower() for t in k) for k in gazetteer._cs}
        extra: dict[tuple[str, ...], str] = {}
        for term in extra_terms:
            key = tuple(t.lower() for t in _key(term))
            # A keyword spelled like a case-sensitive alias ("go") must not loosen it.
            if key and key not in case_sensitive_lowered and not gazetteer.extract(term):
                extra.setdefault(key, " ".join(term.lower().split()))
        for key, canon in extra.items():  # after the loop: keywords do not hide each other
            gazetteer._ci.setdefault(key, canon)
            gazetteer._max_len = max(gazetteer._max_len, len(key))
        gazetteer.extra_skills = frozenset(
            canon for key, canon in extra.items() if gazetteer._ci[key] == canon
        )
        gazetteer.owner_skills = frozenset(
            gazetteer._cs.get(key) or gazetteer._ci[tuple(t.lower() for t in key)]
            for _, alias, _ in mine
            if (key := _key(alias))
        )
        return gazetteer

    def extract(self, text: str) -> list[Mention]:
        """Every skill mention in reading order, longest alias first, non-overlapping."""
        stripped, index = _strip_accents(text)
        toks = _tokens(stripped)
        exact = [t for t, _, _ in toks]
        lowered = [t.lower() for t in exact]
        mentions: list[Mention] = []
        i = 0
        while i < len(toks):
            for n in range(min(self._max_len, len(toks) - i), 0, -1):
                canon = self._cs.get(tuple(exact[i : i + n]))
                # Tokens hold neither character, so a hit is on a neighbour.
                if (
                    canon
                    and n == 1
                    and _GLUE.search(stripped, max(toks[i][1] - 1, 0), toks[i][2] + 1)
                ):
                    canon = None
                canon = canon or self._ci.get(tuple(lowered[i : i + n]))
                if canon:
                    start, last = toks[i][1], toks[i + n - 1][2] - 1
                    if index is not None:
                        start, last = index[start], index[last]
                    mentions.append(Mention(canon, start, last + 1))
                    i += n
                    break
            else:
                i += 1
        return mentions

    def skills(self, text: str) -> set[str]:
        return {m.skill for m in self.extract(text)}

    def related(self, a: str, b: str) -> bool:
        """Both skills are in the same ``@family`` (families ending in "!" give no credit)."""
        family = self._families.get(a)
        return family is not None and family == self._families.get(b) and not family.endswith("!")
