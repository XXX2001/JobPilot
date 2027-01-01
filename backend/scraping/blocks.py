"""One rule for every way into a site: what a page is when the site objects instead of answering.

A block ends the visit at once. Nothing waits for a check to pass, loads the page again or tries
another way in.
"""

from __future__ import annotations

import re
from html import unescape
from urllib.parse import unquote, urlsplit

REFUSED_STATUS = frozenset({401, 403, 429, 999})
CHECK_PAGE, SIGN_IN_PAGE = "a check page", "a sign-in page"
_CHECK_PATHS = frozenset({"checkpoint", "sorry"})
_SIGN_IN_PATHS = frozenset(
    {"authwall", "login", "signin", "sign-in", "signup", "uas", "connexion"})
_LOCALE = re.compile(r"[a-z]{2}(?:[-_][a-z]{2})?")
# The whole title or its first part: "Security Check Officer" is a job, not a challenge.
_CHECK_TITLE = re.compile(
    r"(?:just a moment|attention required|access denied|security check|unusual traffic"
    r"|are you a robot|verify (?:that )?you are (?:a )?human|human verification|"
    r"(?:error |http )?(?:401|403|429)(?: (?:forbidden|unauthorized|too many requests))?|"
    r"forbidden|too many requests|pardon our interruption|blocked|request blocked|"
    r"un instant|un moment|"
    r"v[ée]rification de s[ée]curit[ée]|acc[èe]s (?:refus[ée]|interdit)|"
    r"[êe]tes[- ]vous un robot|einen moment|zugriff verweigert|sicherheits[üu]berpr[üu]fung)"
    r"[\s.!?…]*(?:$|[-|:–])",
    re.IGNORECASE,
)


def path_of(url: str) -> str:
    """The path of an address, without the language that many sites put in front of it."""
    parts = unquote(urlsplit(url).path).strip("/").split("/")
    return "/".join(parts[1:] if len(parts) > 1 and _LOCALE.fullmatch(parts[0].lower()) else parts)


def at(url: str) -> str:
    """What the page at this address is when it is not content, in words; else ""."""
    first = path_of(url).lower().split("/")[0]
    if first in _CHECK_PATHS:
        return CHECK_PAGE
    return SIGN_IN_PAGE if first in _SIGN_IN_PATHS else ""


def of(url: str, title: str = "", status: int = 200) -> str:
    """How the site objects, in words, or ""."""
    if status in REFUSED_STATUS:
        return f"HTTP {status}"
    return at(url) or (CHECK_PAGE if _CHECK_TITLE.match(unescape(title).strip()) else "")
