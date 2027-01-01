"""The owner's professional profile as text for a model, without recognisable contact details."""

from __future__ import annotations

import logging
import re
import unicodedata
from pathlib import Path

from backend.config import settings
from backend.latex.artifacts import resolve_base_source, resolve_data_path
from backend.matching.cv_parser import latex_to_text
from backend.models.user import UserProfile

logger = logging.getLogger(__name__)

MAX_CHARS = 6000
_LATEX = re.compile(
    r"\\(?:begin|end)\{[^}]*\}|\\[a-zA-Z]+\*?(?:\[[^]]*\])?|[{}\\]")
_PRIVATE = [re.compile(pattern, flags) for pattern, flags in (
    (r"\b[\w.+%-]+@[\w.-]+\.[a-zA-Z]{2,}\b", 0),
    (r"\b[\w.+-]+\s*[\[(]\s*(?:at|arobase)\s*[\])]\s*[\w.-]+", re.IGNORECASE),
    (r"(?:https?://|www\.)\S+", re.IGNORECASE),
    (r"\b(?:[\w-]+\.)+[a-z]{2,}/\S+", re.IGNORECASE),
    (r"\b\d{1,2}\s*[./-]\s*\d{1,2}\s*[./-]\s*(?:19|20)\d{2}\b", 0),  # a full date
    (r"\b\d{1,4}\s*(?:bis|ter)?\s*,?\s+(?:rue|avenue|av\.|boulevard|bd|place|chemin|impasse|"
     r"allée|quai|cours|route)\s[^\n,;.|]{1,50}|"
     r"\b\d{1,4}\s+(?:[A-Z][\w'-]+\s+){1,3}(?:Street|Road|Avenue|Lane|Drive)\b|"
     r"\b[A-ZÄÖÜ][\wäöüß-]*(?:straße|strasse|str\.|weg|platz)\s+\d{1,4}[a-z]?\b", 0),
    (r"\b\d{5}\s+[A-ZÀ-Ý][\w'À-ÿ-]+(?:[ -][A-ZÀ-Ý][\w'À-ÿ-]+)*", 0),  # a postcode and its town
)]
_YEARS_OR_PHONE = re.compile(
    r"(?P<years>(?:19|20)\d{2}\s*[-–—]{1,2}\s*(?:19|20)\d{2})|(?<!\w)\+?\d[\d ()+.\-]{6,}\d(?!\w)")


def _cv_body(profile: UserProfile | None) -> str:
    """The CV from its first section on; else the owner's list of skills; else ""."""
    data = Path(settings.jobpilot_data_dir)
    path = resolve_data_path(profile.base_cv_path if profile else None, data)
    if path is None:  # named here, so that the shared resolver does not log it
        found = next(iter(sorted((data / "templates").glob("*.tex"))), None)
        path = resolve_base_source(str(found), data, "*.tex") if found else None
    skills = data / "my_skills.txt"
    try:
        if path is None:
            return skills.read_text(encoding="utf-8") if skills.is_file() else ""
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        logger.warning("Shortlist: profile text could not be read")
        return ""
    # What the owner commented out is in no document an employer sees.
    text = re.sub(r"(?<!\\)((?:\\\\)*)%.*", r"\1", text)
    text = text.split(r"\begin{document}", 1)[-1].split(r"\end{document}", 1)[0]
    # Name, address and links stand before the first section.
    head, section, body = text.partition(r"\section")
    return section + body if section and len(body) > len(head) else text


def _own_values(profile: UserProfile | None) -> list[str]:
    """The profile's own values and the parts of the name, also without accents; longest first."""
    if profile is None:
        return []
    values = [value or "" for value in (
        profile.full_name, profile.email, profile.phone, profile.location, profile.linkedin_url)]
    values += re.findall(r"[^\W\d_]{3,}", values[0])
    values += ["".join(char for char in unicodedata.normalize("NFKD", value)
                       if not unicodedata.combining(char)) for value in values]
    return sorted(set(values) - {""}, key=len, reverse=True)


def profile_text(profile: UserProfile | None, keywords: list[str]) -> str:
    """Professional evidence for a model.

    The CV's heading, its comments, the profile's own values, addresses, links, phone numbers
    and full dates are removed. This is pattern matching: unusual wording can still pass.
    """
    body = " ".join(_LATEX.sub(" ", latex_to_text(_cv_body(profile))).split())
    searches = ", ".join(keywords)
    own = [re.compile(r"(?<!\w)" + re.escape(value) + r"(?!\w)", re.IGNORECASE)
           for value in _own_values(profile)]

    def clean(text: str) -> str:
        for pattern in own + _PRIVATE:
            text = pattern.sub("", text)
        return _YEARS_OR_PHONE.sub(
            lambda m: m[0] if m["years"] or len(re.sub(r"\D", "", m[0])) < 9 else "", text)

    body, searches = " ".join(clean(body).split())[:MAX_CHARS], clean(searches)
    # Not through sanitize_for_prompt: it logs suspicious lines, and this is the owner's CV.
    return "\n".join(filter(None, [body, f"Searches for: {searches}" if searches.strip() else ""]))
