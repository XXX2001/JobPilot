"""Answer "how many years with X" from one stored list of skills and years.

Job boards ask this question for any tool or field, so no list of stored answers is complete.
The owner keeps one answer named "Years of experience by skill":

    Excel / Microsoft Excel: 1; laboratory analysis: 1; anything else: 0

A question gets a number only when its whole wording is one of the known ones and it names one
subject. The subject counts for a skill only when it is that name: "Excel VBA" is not "Excel".
"Anything else" claims a year only of a subject that the CV names, never of a skill that the
applicant does not have. The list itself is never an answer, so no model is shown it (live
2027-01-01: a model typed the whole list into one field).
"""

import hashlib
import re

from backend.applier.harness.form_model import Fact, _normal, owner_only

MEANING = "Years of experience by skill"
_REST = "anything else"
_ASKED = [re.compile(pattern) for pattern in (
    r"how many years of (?:(?:work|professional) )?experience do you (?:currently )?have "
    r"(?:with|in|using) (?P<x>.+)",
    r"how many years of (?P<x>.+?) experience do you (?:currently )?have",
    r"how many years have you (?:used|been using|worked with) (?P<x>.+)",
    r"(?:number of )?years of (?:(?:work|professional) )?experience (?:with|in|using) (?P<x>.+)",
    r"depuis combien d'annees utilisez-vous (?P<x>.+)",
    r"(?:depuis )?combien d'annees d'experience (?:professionnelle )?avez-vous "
    r"(?:en tant que|comme|en|avec|dans|sur) (?P<x>.+)",
    r"combien d'annees d'experience (?:en|avec|dans|sur) (?P<x>.+?) avez-vous",
)]
# Two subjects, a condition or a level ask for more than one number of the list can say.
_MORE = re.compile(
    r"[,;:?!()]|\b(?:and|or|et|ou|not|without|sans|since|depuis|as|comme|than|least|moins|"
    r"related|similar|equivalent|years?|annees?|total|that|which|who|qui|que)\b")
_KIND = {"work", "professional", "relevant", "total", "overall", "of", "previous", "prior"}


# Brackets that only explain the name before them. "Excel (VBA macros)" asks for something else.
_EXPLAINED = re.compile(
    r"\s*\((?:programming language|langage de programmation|langage|programmiersprache|"
    r"spreadsheet|tableur|tabellenkalkulation|software|logiciel)\)")


def is_list(fact: Fact) -> bool:
    """Also the list for one language, whose name ends with that language."""
    return _normal(fact.meaning).startswith(_normal(MEANING))


def plain(question: str) -> str:
    return _EXPLAINED.sub("", _normal(question)).strip(" *:?.")


def one_subject(text: str) -> str | None:
    x = re.sub(r"^(?:(?:the|le|la|les|du|de la|des)\s+|l')", "", text).strip()
    return None if not x or x in _KIND or len(x.split()) > 5 or _MORE.search(x) else x


def subject(question: str) -> str | None:
    """What the years are asked for, or None for another question."""
    text = plain(question)
    found = next((m for pattern in _ASKED if (m := pattern.fullmatch(text))), None)
    return one_subject(found["x"]) if found else None


def years_by_skill(value: str) -> dict[str, str]:
    """The stored list. An entry that is not "names: whole number" makes it unusable."""
    found = {}
    for entry in filter(None, (part.strip() for part in value.split(";"))):
        names, _, years = entry.rpartition(":")
        if not names or not re.fullmatch(r"\d{1,2}", years.strip()):
            return {}
        for name in names.split(" / "):
            found[_normal(name).strip()] = years.strip()
    return found


def _in_cv(subject: str, cv_text: str) -> bool:
    # "C" stands in every CV with a temperature or a vitamin.
    return len(subject) > 2 and bool(
        re.search(r"(?<!\w)" + re.escape(subject) + r"(?!\w)", _normal(cv_text)))


def answer(question: str, facts: list[Fact], cv_text: str = "") -> Fact | None:
    """A fact for this very question, or None: then it is asked like any other."""
    stored = next((f for f in facts if is_list(f)), None)
    asked = subject(question)
    if stored is None or asked is None or owner_only(question):
        return None
    known = years_by_skill(stored.value)
    years = known.get(asked)
    if years is None and (known.get(_REST) == "0" or _in_cv(asked, cv_text)):
        years = known.get(_REST)
    if years is None:
        return None
    digest = hashlib.sha256(_normal(question).encode()).hexdigest()[:12]
    return Fact("years_" + digest, question.strip().rstrip(" *:"), years)
