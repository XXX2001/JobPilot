# pyright: reportPrivateUsage=false
"""Rank a posting on its title alone, before its description is known.

A search card carries a title, a company and a place. Its match score is then one of two flat
values (``scorer.PROVISIONAL_KEYWORD_SCORE``), so the matches of a search have no order. This
rank (0 to 100) gives them one: how close the title is to the owner's search keywords, which
skills of the CV it names, the place, and the contract and level the owner stated. No model,
no network. It orders the queue and says whose description is read first; it never replaces
the score and never removes a match.
"""

from __future__ import annotations

import re
from typing import Any, cast

from backend.matching.filters import JobFilters
from backend.matching.gazetteer import Gazetteer, fold, plain_title
from backend.matching.scorer import (
    _has_any,
    _non_technical,
    _place,
    _wanted,
    keyword_skills,
)

KEYWORD_POINTS = 50.0  # the title holds a whole search keyword; less for a part of one
SKILL_POINTS = 12.0  # per skill of the CV in the title, up to SKILL_MAX
FAMILY_POINTS = 6.0  # per skill of the same family as a CV skill
SKILL_MAX = 25.0
UNKNOWN_SKILL_POINTS = 5.0  # taken off per title skill the CV does not have, up to 10
PLACE_POINTS = 10.0  # the place is one the owner searches in
STATED_POINTS = 8.0  # the title names a contract or level the owner asked for
NOT_STATED_POINTS = 20.0  # taken off: it names one the owner did not ask for
OTHER_FIELD_POINTS = 30.0  # taken off: a non-technical title, or a technician title refused

_WORD = re.compile(r"[^\W_]+")
_TECHNICIAN = re.compile(r"\b(?:technicien\w*|technicians?|techniker\w*)\b")
# What a title can say about the contract and the level, on accent-folded lowercase text.
# The same pattern recognises the owner's own wording in the criteria.
_CONTRACTS = {
    # Not "early-stage" or "multi-stage": the word must stand alone.
    "internship": re.compile(
        r"(?<![\w-])(?:stages?(?!-)|stagiaires?|interns?|internships?|trainees?|pfe|praktik\w*)\b"
    ),
    "apprenticeship": re.compile(r"\b(?:alternan\w*|apprenti\w*|apprentice\w*|werkstudent\w*)\b"),
    "doctorate": re.compile(r"\b(?:these|phd|doctora\w*|cifre|postdoc\w*|post-doc\w*)\b"),
    "freelance": re.compile(r"\b(?:freelance|independant\w*|contractor)\b"),
    "temporary": re.compile(r"\b(?:cdd|interim\w*|temporary|befristet)\b"),
    "permanent": re.compile(r"\b(?:cdi|permanent(?! magnet)|unbefristet)\b"),
}
_LEVELS = {
    "junior": re.compile(r"\b(?:junior|jr|debutant\w*|entry[- ]level|graduate|jeune diplome\w*)\b"),
    "senior": re.compile(r"\b(?:senior|sr|confirme\w*|experimente\w*|expert\w*)\b"),
    "lead": re.compile(
        r"\b(?:lead(?![- ]acid)|principal|staff|head|chief|director|directeur|directrice|manager"
        r"|responsable|vp)\b"
    ),
}


def _closeness(keywords: list[str], title: str) -> float:
    """0 to 1: the largest share of one keyword's words that the title holds.

    Two words count as the same when one starts with the other's first five letters
    ("robotique", "robotics"), which covers plurals and the French and English forms.
    """
    words = _WORD.findall(title)
    best = 0.0
    for keyword in keywords:
        wanted = _WORD.findall(fold(keyword))
        if not wanted:
            continue
        held = sum(
            any(w == t or (len(w) >= 5 and len(t) >= 5 and w[:5] == t[:5]) for t in words)
            for w in wanted
        )
        best = max(best, held / len(wanted))
    return best


def _stated(patterns: dict[str, re.Pattern[str]], title: str, wanted: object) -> float:
    """Points for what the title says about a criterion the owner gave (a list of texts)."""
    if not isinstance(wanted, list) or not wanted:
        return 0.0  # not given: never held against a posting
    said = [name for name, pattern in patterns.items() if pattern.search(title)]
    if not said:
        return 0.0
    asked = " ; ".join(fold(str(entry)) for entry in cast(list[object], wanted))
    if any(patterns[name].search(asked) for name in said):
        return STATED_POINTS
    return -NOT_STATED_POINTS


def title_fails(title: str, criteria: dict[str, Any] | None) -> bool:
    """Does the title alone already break a criterion the owner gave?

    True for a technician title when the owner refused those, and for a title that names a
    contract or a level while the owner asked for others. Such a posting keeps its match
    and its place in the queue; only its description is not fetched, because the requests
    a site allows are few. A criterion that was not given never fails a title.
    """
    criteria = criteria or {}
    folded = fold(title)
    if criteria.get("technician_ok") is False and _TECHNICIAN.search(folded):
        return True
    return (
        _stated(_CONTRACTS, folded, criteria.get("contracts")) < 0
        or _stated(_LEVELS, folded, criteria.get("levels")) < 0
    )


def title_rank(
    title: str,
    location: str,
    filters: JobFilters,
    criteria: dict[str, Any] | None,
    cv: frozenset[str],
    gaz: Gazetteer,
) -> float:
    """The rank of a posting known by its title and place only (0 to 100)."""
    title = plain_title(title)
    criteria = criteria or {}
    folded = fold(title)
    title_skills = gaz.skills(title)
    # The whole keyword as words; else the skill it names ("Ingénieur Robotique" for
    # "robotics engineer"), which says less about the job than the whole keyword does.
    whole = _has_any(filters.keywords, folded)
    names_skill = not title_skills.isdisjoint(keyword_skills(tuple(filters.keywords), gaz))
    close = _closeness(filters.keywords, folded)
    names_keyword = whole or names_skill
    rank = KEYWORD_POINTS * (
        1.0 if whole else 0.6 + 0.4 * close if names_skill else 0.8 * close
    )

    have = [s for s in title_skills if s in cv or s in gaz.extra_skills]
    near = [s for s in title_skills if s not in have and any(gaz.related(s, own) for own in cv)]
    rank += min(SKILL_MAX, SKILL_POINTS * len(have) + FAMILY_POINTS * len(near))
    if cv:
        unknown = len(title_skills) - len(have) - len(near)
        rank -= min(2 * UNKNOWN_SKILL_POINTS, UNKNOWN_SKILL_POINTS * unknown)

    places, _countries = _wanted(tuple(filters.locations))
    if places and _has_any(list(places), _place(location)):
        rank += PLACE_POINTS

    if not names_keyword and _non_technical(folded):
        rank -= OTHER_FIELD_POINTS
    if criteria.get("technician_ok") is False and _TECHNICIAN.search(folded):
        rank -= OTHER_FIELD_POINTS
    rank += _stated(_CONTRACTS, folded, criteria.get("contracts"))
    rank += _stated(_LEVELS, folded, criteria.get("levels"))
    return round(max(0.0, min(100.0, rank)), 1)


__all__ = ["title_fails", "title_rank"]
