"""Read the pages of job boards whose structure is regular, in code.

A reader returns ``None`` when it does not recognise the page: the caller may then ask the
writing model (``backend/scraping/scrapling_fetcher.py``). A recognised page without a job
gives an empty list, and no model is asked.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass
from urllib.parse import parse_qs, urlsplit

from lxml import html as lxml_html

from backend.defaults import MAX_LEN_DESCRIPTION
from backend.models.schemas import RawJob
from backend.scraping.budget import site_key
from backend.scraping.html_text import html_to_markdown
from backend.scraping.sources.base import ITEM_ERRORS, skip_item
from backend.scraping.sources.linkedin_guest import URN_PREFIX, _posted_at, _text
from backend.security.sanitizer import sanitize_for_prompt

# Boards searched signed out, page by page, inside the request budget (plan.py).
PACED_SITES: frozenset[str] = frozenset(
    {"linkedin", "indeed", "google_jobs", "welcome_to_the_jungle", "glassdoor"}
)


def is_paced(source) -> bool:
    """Is this job source a job board, searched only by the paced plan?

    Also with the page fetcher switched off: a board is then not searched at all, because
    nothing else keeps its requests inside the budget.
    """
    return source.type == "browser" and source.name in PACED_SITES


# The site of a posting link, by registrable domain.
_SITES = {"linkedin.com": "linkedin"}
# One address per posting, without the tracking query of the card's link.
LINKEDIN_POSTING = "https://www.linkedin.com/jobs/view/{}/"
_JOB_ID = re.compile(r"/jobs/view/(?:[^/?#]*-)?(\d+)(?:[/?#]|$)")


def _has_class(name: str) -> str:
    return f"contains(concat(' ', normalize-space(@class), ' '), ' {name} ')"


def _tree(page: str):
    try:
        return lxml_html.fromstring(page)
    except (ValueError, lxml_html.etree.ParserError):
        return None


def _linkedin_cards(page: str, page_url: str) -> list[RawJob] | None:  # noqa: ARG001
    """The cards of a signed-out LinkedIn search page, or of its "more jobs" fragment."""
    tree = _tree(page)
    if tree is None:
        return None
    cards = tree.xpath(f"//*[{_has_class('base-search-card')} or {_has_class('job-search-card')}]")
    if not cards:
        # A search without a result still shows its list or says so.
        empty = tree.xpath(
            f"//*[{_has_class('jobs-search__results-list')} or {_has_class('no-results')}]"
        )
        return [] if empty else None
    jobs: list[RawJob] = []
    seen: set[str] = set()
    for card in cards:
        href = next(iter(card.xpath(f".//a[{_has_class('base-card__full-link')}]/@href")), "")
        if not href and card.tag == "a":
            href = card.get("href") or ""
        urn = card.get("data-entity-urn") or ""
        job_id = urn[len(URN_PREFIX) :].strip() if urn.startswith(URN_PREFIX) else ""
        if not job_id.isdigit():
            found = _JOB_ID.search(urlsplit(href).path + "/")
            job_id = found.group(1) if found else ""
        title = _text(card, f".//*[{_has_class('base-search-card__title')}]")
        if not job_id or not title or job_id in seen:
            continue
        seen.add(job_id)
        url = LINKEDIN_POSTING.format(job_id)
        try:
            jobs.append(
                RawJob(
                    external_id=f"li-{job_id}",
                    title=sanitize_for_prompt(title, 300, "title"),
                    company=sanitize_for_prompt(
                        _text(card, f".//*[{_has_class('base-search-card__subtitle')}]"),
                        200,
                        "company",
                    ),
                    location=sanitize_for_prompt(
                        _text(card, f".//*[{_has_class('job-search-card__location')}]"),
                        200,
                        "location",
                    ),
                    url=url,
                    apply_url=url,
                    posted_at=_posted_at(card),
                    source_name="linkedin",
                )
            )
        except ITEM_ERRORS as exc:
            skip_item("linkedin", exc)
    return jobs


def _linkedin_posting(page: str) -> str | None:
    """The text of a signed-out LinkedIn posting page, with its criteria list."""
    tree = _tree(page)
    if tree is None:
        return None
    blocks = tree.xpath(f"//*[{_has_class('show-more-less-html__markup')}]")
    if not blocks:
        return None
    text = html_to_markdown(str(lxml_html.tostring(blocks[0], encoding="unicode")))
    facts = []
    for item in tree.xpath(f"//*[{_has_class('description__job-criteria-item')}]"):
        label = _text(item, f".//*[{_has_class('description__job-criteria-subheader')}]")
        value = _text(item, f".//*[{_has_class('description__job-criteria-text')}]")
        if label and value:
            facts.append(f"{label}: {value}")
    text = "\n\n".join(filter(None, [text.strip(), "\n".join(facts)]))
    text = re.sub(r"\n{3,}", "\n\n", text)
    return sanitize_for_prompt(text, MAX_LEN_DESCRIPTION, "description").strip()


@dataclass(frozen=True)
class MemberPosting:
    """What a posting page shows to a member who is signed in."""

    text: str
    # "external" when the page links to the employer's own form; "" when it does not say.
    apply_method: str = ""


# The signed-in page has generated class names, which change. These attributes name what an
# element is: the text box of the description, its "more" button, the company's own text.
_TEXT_BOX = "@data-testid='expandable-text-box'"
_MORE_BUTTON = "@data-testid='expandable-text-button'"
_COMPANY_BLOCK = "starts-with(@componentkey, 'JobDetails_AboutTheCompany')"
# The same two, for a script in the page: whether the description is drawn yet.
MEMBER_TEXT_BOX_CSS = {
    "linkedin": (
        '[data-testid="expandable-text-box"]',
        '[componentkey^="JobDetails_AboutTheCompany"]',
    )
}
# LinkedIn sends a member to another site through this address, with the target in ``url``.
_LEAVES_LINKEDIN = "/safety/go"


def _leaves_linkedin(href: str) -> bool:
    """Is this a link of LinkedIn that leads to another site?"""
    try:
        parts = urlsplit(href)
        if _SITES.get(site_key(href)) != "linkedin" or not parts.path.startswith(_LEAVES_LINKEDIN):
            return False
        target = (parse_qs(parts.query).get("url") or [""])[0]
        return bool(target) and _SITES.get(site_key(target)) != "linkedin"
    except ValueError:
        return False


def _linkedin_member_posting(page: str) -> MemberPosting | None:
    """The description on a LinkedIn posting page as a signed-in member sees it.

    The description is the first text box that is not the company's text about itself. The
    box holds the whole text; the page only shows less of it. How to apply is read from the
    part of the page before the description: a link that leaves LinkedIn there is the
    employer's form. The page's wording is not looked at, so its language does not matter.
    """
    tree = _tree(page)
    if tree is None:
        return None
    boxes = tree.xpath(f"//*[{_TEXT_BOX}][not(ancestor::*[{_COMPANY_BLOCK}])]")
    if not boxes:
        return None
    box = deepcopy(boxes[0])
    for button in box.xpath(f".//*[{_MORE_BUTTON}] | .//button"):
        button.drop_tree()  # "… more" is the page's own control, not the employer's text
    text = html_to_markdown(str(lxml_html.tostring(box, encoding="unicode", with_tail=False)))
    text = re.sub(r"[ \t]+\n", "\n", text)  # a line break of the page, not of Markdown
    text = re.sub(r"\n{3,}", "\n\n", text)
    text = sanitize_for_prompt(text, MAX_LEN_DESCRIPTION, "description").strip()
    # The employer's form is behind a button: a link with an icon, before the description.
    # A plain link in a text there says nothing about how to apply.
    links = boxes[0].xpath("preceding::a[@href][.//svg]/@href")
    external = any(_leaves_linkedin(str(href)) for href in links)
    return MemberPosting(text, "external" if external else "")


def _linkedin_member_address(url: str) -> str | None:
    found = _JOB_ID.search(urlsplit(url).path + "/")
    return LINKEDIN_POSTING.format(found.group(1)) if found else None


_CARD_READERS: dict[str, Callable[[str, str], list[RawJob] | None]] = {
    "linkedin": _linkedin_cards,
}
_POSTING_READERS: dict[str, Callable[[str], str | None]] = {"linkedin": _linkedin_posting}
_MEMBER_POSTING_READERS: dict[str, Callable[[str], MemberPosting | None]] = {
    "linkedin": _linkedin_member_posting,
}
_MEMBER_ADDRESSES: dict[str, Callable[[str], str | None]] = {"linkedin": _linkedin_member_address}
# Cards on a full search page: a shorter page is the last one.
PAGE_SIZE = {"linkedin": 25}


def site_of(url: str) -> str | None:
    """The board a posting link belongs to, when its pages can be read in code."""
    try:
        return _SITES.get(site_key(url))
    except ValueError:
        return None


def has_card_reader(site: str) -> bool:
    return site in _CARD_READERS


def has_member_reader(site: str | None) -> bool:
    """Can a posting page of this board be read as the signed-in member sees it?"""
    return site in _MEMBER_POSTING_READERS


_WALL = re.compile(r"""type\s*=\s*["']?password|authwall""", re.IGNORECASE)
# What a real page of the board holds even when its class names have changed: a link to a
# posting on a search page, the structured-data type on a posting page.
_CONTENT_HINTS = {"linkedin": {"search": "/jobs/view/", "enrich": "JobPosting"}}


def is_wall(site: str | None, kind: str, page: str) -> bool:
    """Is this page of a known board a sign-in wall served in place of the content?

    True only when all three hold: the page asks to sign in, the code reader does not find
    what the page should hold, and the page shows no other sign of that content. A real page
    can carry a sign-in form too, and a real page whose class names changed must still go
    to the model, so the form alone and the reader alone prove nothing.
    """
    hint = _CONTENT_HINTS.get(site or "", {}).get("enrich" if kind == "enrich" else "search")
    if not site or not hint or hint in (page or "") or not _WALL.search(page or ""):
        return False
    if kind == "enrich":
        return site in _POSTING_READERS and read_posting(site, page) is None
    return site in _CARD_READERS and read_cards(site, page) is None


def read_cards(site: str, page: str, page_url: str = "") -> list[RawJob] | None:
    """The jobs of a search page, or None when ``site`` has no reader or the page is not
    the one the reader knows."""
    reader = _CARD_READERS.get(site)
    return reader(page, page_url) if reader else None


def read_posting(site: str | None, page: str) -> str | None:
    """The text of a posting page, or None when it cannot be read in code."""
    reader = _POSTING_READERS.get(site or "")
    return reader(page) if reader else None


def member_posting_url(url: str) -> str | None:
    """The address at which a signed-in member opens this posting, or None when the link
    is not a posting of a board with such a reader.

    A stored link can name a country host of the board or carry the title before the
    number. The owner's session belongs to the main host, so the posting is opened there,
    by its number.
    """
    try:
        address = _MEMBER_ADDRESSES.get(site_of(url) or "")
        return address(url) if address else None
    except ValueError:
        return None


def read_member_posting(site: str | None, page: str) -> MemberPosting | None:
    """The posting on a page of the signed-in JobPilot Chrome, or None when the page does
    not show a description where the reader knows it."""
    reader = _MEMBER_POSTING_READERS.get(site or "")
    return reader(page) if reader else None


__all__ = [
    "MEMBER_TEXT_BOX_CSS",
    "PACED_SITES",
    "PAGE_SIZE",
    "MemberPosting",
    "has_card_reader",
    "has_member_reader",
    "is_paced",
    "is_wall",
    "member_posting_url",
    "read_cards",
    "read_member_posting",
    "read_posting",
    "site_of",
]
