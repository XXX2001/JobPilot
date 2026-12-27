"""Phase 1 heuristic classifier — zero-cost, deterministic.

Returns ``(category, confidence ∈ (0, 0.85], ats_vendor | None)``.
Confidence is capped below 1.0 so the Phase 2 LLM tier can override.
"""

from __future__ import annotations

import html
import re
import unicodedata
from typing import Optional

# Sender domain (or fragment) → ATS vendor name. Matches use a *contains* test
# so tenant-scoped Workday hosts like "careers.acme.myworkday.com" still hit.
ATS_DOMAINS: dict[str, str] = {
    "greenhouse-mail.io": "greenhouse",
    "greenhouse.io": "greenhouse",
    "hire.lever.co": "lever",
    "jobs.lever.co": "lever",
    "myworkday.com": "workday",
    "myworkdayjobs.com": "workday",
    "ashbyhq.com": "ashby",
    "workablemail.com": "workable",
    "workable.com": "workable",
    "smartrecruiters.com": "smartrecruiters",
    "taleo.net": "taleo",
    "icims.com": "icims",
    "bamboohr.com": "bamboohr",
}

# Newsletters / job-board digests we should never escalate.
NOISE_DOMAINS: tuple[str, ...] = (
    "newsletter@indeed.com",
    "linkedin-jobs@linkedin.com",
    "alerts@glassdoor.com",
)

REJECTION_PATTERNS = [
    re.compile(p, re.IGNORECASE) for p in [
        r"\bnot moving forward\b",
        r"\bunfortunately\b.*\b(decided|chosen)\b",
        r"\bdecided to (proceed|move forward) with other\b",
        r"\bregret(fully)? (to )?inform(ing)?\b",
        r"\bnot (the )?right fit\b",
        r"\bwon't be moving forward\b",
    ]
]
# An optional adverb follows the auxiliary, never "pas": "pas encore" is pending.
_ADVERB = r"(?:\w+\s+)?"
# "ne pouvons donner suite qu'aux ..." and "... à toutes les candidatures" are general notices.
_SUITE = (
    r"(?:donner|réserver) (?:(?:une|de) )?suite\b"
    r"(?!(?: favorable)? (?:qu['e]|à tou(?:te)?s les))"
)
_FRENCH_REJECTION_PATTERNS = [
    re.compile(p, re.IGNORECASE) for p in [
        rf"\bn'(?:a|ont)\s+{_ADVERB}pas (?:été|pu être) (?:retenue?s?|sélectionnée?s?)\b",
        rf"\bn'(?:a|ont)\s+{_ADVERB}pas retenu (?:toute )?notre attention\b",
        rf"\bn'est\s+{_ADVERB}pas retenue?\b",
        rf"\bn'avons\s+{_ADVERB}pas (?:pu )?(?:retenue?|retenir)\b",
        rf"\bne (?:pouvons|pourrons|souhaitons)\s+{_ADVERB}(?:pas )?(?:y )?{_SUITE}",
        rf"\bne donnerons\s+{_ADVERB}pas (?:(?:une|de) )?suite\b",
        rf"\bne (?:pas (?:pouvoir )?|pouvoir )(?:y )?{_SUITE}",
        r"\bne pas (?:pouvoir )?retenir (?:votre|ta)\b",
        r"\b(?:avons le|sommes au|ai le|suis au) regret (?:de\b|d')",
    ]
]
_FRENCH_CONDITION = re.compile(
    r"\b(?:sans (?:aucune? )?(?:réponse|retour|nouvelles?)|"
    r"(?:en l'absence|à défaut|faute) de (?:réponse|retour|nouvelles?)|"
    r"si vous n'avez (?:pas|reçu)|si vous ne recevez|(?:passé|au-delà de) ce délai|"
    r"considérer que)\b",
    re.IGNORECASE,
)
# The rejection wording sits in a conditional clause: "Si votre candidature n'est pas
# retenue, ...". Only that clause counts: "Même si votre profil est intéressant, nous
# n'avons pas retenu votre candidature" is a rejection. A short aside such as
# "si, après étude, votre candidature ..." does not end the clause.
_FRENCH_CONDITIONAL_CLAUSE = re.compile(
    r"\b(?:si|s'ils?|(?:cas|hypothèse|éventualité) où|lorsqu(?:e|'\w+)|quand|"
    r"dont (?:la candidature|le profil))\b"
    r"(?:(?:\s+[\w'-]+){0,2}\s*,[^,]*,)?(?:(?!\bmais\b)[^,])*$",
    re.IGNORECASE,
)


def _french_rejection(sentence: str) -> bool:
    if _FRENCH_CONDITION.search(sentence):
        return False
    return any(
        not _FRENCH_CONDITIONAL_CLAUSE.search(sentence[: match.start()])
        for pattern in _FRENCH_REJECTION_PATTERNS
        for match in pattern.finditer(sentence)
    )


INTERVIEW_PATTERNS = [
    re.compile(p, re.IGNORECASE) for p in [
        r"\binterview\b.*\b(invitation|invite|scheduling)\b",
        r"\b(invitation|invite)\b.*\binterview\b",
        r"\bnext step(s)?\b.*\b(call|chat|conversation)\b",
        r"\b(would|are) you available\b",
        r"\bcalendly\.com\b",
        r"\bsavvycal\.com\b",
        r"\bcal\.com\b",
    ]
]
OFFER_PATTERNS = [
    re.compile(p, re.IGNORECASE) for p in [
        r"\boffer letter\b",
        r"\bcompensation (package|details)\b",
        r"\bpleased to extend\b",
        r"\bwelcome aboard\b",
    ]
]

_MAX_HEURISTIC_CONFIDENCE = 0.85


def _vendor_for(from_address: str) -> Optional[str]:
    # Match against the domain part only. A vendor fragment appearing in the
    # local part (e.g. "workable.com@smartrecruiters.com") must not win over
    # the actual sending domain.
    domain = from_address.lower().rsplit("@", 1)[-1]
    for fragment, vendor in ATS_DOMAINS.items():
        if fragment in domain:
            return vendor
    return None


def classify(
    from_address: str, subject: Optional[str], snippet: Optional[str]
) -> tuple[str, float, Optional[str]]:
    """Return (category, confidence, ats_vendor). Confidence in (0, 0.85]."""
    subject, snippet = (
        re.sub(r"\s+", " ", unicodedata.normalize("NFC", html.unescape(text or ""))
               .replace("\u2019", "'").replace("\u02bc", "'")).strip()
        for text in (subject, snippet)
    )
    blob = " ".join(filter(None, [subject, snippet])).strip()
    lower_addr = from_address.lower()

    if any(d in lower_addr for d in NOISE_DOMAINS):
        return "noise", _MAX_HEURISTIC_CONFIDENCE, None

    vendor = _vendor_for(from_address)

    # Subject/body patterns trump default ATS-ack
    for pat in REJECTION_PATTERNS:
        if pat.search(blob):
            return "rejection", _MAX_HEURISTIC_CONFIDENCE, vendor
    for sentence in re.split(r"[.!?;]", subject + ";" + snippet):
        if _french_rejection(sentence):
            return "rejection", _MAX_HEURISTIC_CONFIDENCE, vendor
    for pat in OFFER_PATTERNS:
        if pat.search(blob):
            return "offer", _MAX_HEURISTIC_CONFIDENCE, vendor
    for pat in INTERVIEW_PATTERNS:
        if pat.search(blob):
            return "interview_invite", _MAX_HEURISTIC_CONFIDENCE, vendor

    if vendor is not None:
        return "ats_ack", 0.7, vendor

    return "unknown", 0.0, None
