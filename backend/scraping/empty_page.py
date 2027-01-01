# pyright: basic
"""What a page itself says to its reader: that there is no result, above all."""

from __future__ import annotations

import re

from lxml import etree  # pyright: ignore[reportAttributeAccessIssue] - lxml has no stubs
from lxml import html as lxml_html

# Text that a reader of the page does not see, or that is a choice in a filter.
_UNSEEN_CLASSES = ("hidden", "sr-only", "visually-hidden", "d-none")
_UNSEEN = " or ".join([
    *(f"self::{tag}" for tag in ("script", "style", "template", "noscript", "head", "label",
                                 "option", "select", "button")),
    "@hidden", "@aria-hidden='true'",
    *(f"contains(translate(@style, 'DISPLAYVBTNOEHCR ', 'displayvbtnoehcr'), '{rule}')"
      for rule in ("display:none", "visibility:hidden")),
    *(f"contains(concat(' ', normalize-space(@class), ' '), ' {name} ')"
      for name in _UNSEEN_CLASSES),
])
_EMPTY_PAGE_RE = re.compile(
    r"\baucun(?:e)?\s+(?:offre|résultat|resultat|emploi|poste|annonce)s?\b"
    r"|\bpas de\s+(?:résultat|resultat)s?\b"
    r"|\bn'avons\s+(?:pas|rien)\s+trouvé\b"
    r"|(?<![\d(])0\s+(?:offre|résultat|resultat|emploi|job|result)s?\b"
    r"|\bno\s+(?:matching\s+)?(?:jobs?|results?|openings?|positions?|vacanc(?:y|ies))\b"
    r"|\bdid not match any\b"
    r"|\bcouldn't find any\b"
    r"|δεν βρέθηκαν"
    r"|κανένα αποτέλεσμα"
)


def shown_words(html: str) -> str:
    """What a reader of the page sees, in lower case and with single spaces."""
    if not html.strip():
        return ""
    try:
        tree = lxml_html.fromstring(html.encode(), parser=lxml_html.HTMLParser(encoding="utf-8"))
    except (etree.ParserError, ValueError):
        return ""
    if tree.xpath(f"self::*[{_UNSEEN}]"):
        return ""
    words = " ".join(str(t) for t in tree.xpath(f"//text()[not(ancestor::*[{_UNSEEN}])]"))
    return " ".join(words.casefold().replace("’", "'").split())


def says_empty(html: str) -> bool:
    """Whether the page itself says there is no result, in French, English or Greek."""
    return bool(_EMPTY_PAGE_RE.search(shown_words(html)))
