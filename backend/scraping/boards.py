# pyright: basic
"""Read the pages of job boards whose structure is regular, in code.

A reader returns ``None`` when it does not recognise the page: the caller may then ask the
writing model (``backend/scraping/scrapling_fetcher.py``). A recognised page without a job
gives an empty list, and no model is asked.
"""

from __future__ import annotations

import re
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timedelta
from urllib.parse import parse_qs, urlsplit

from lxml import html as lxml_html

from backend.defaults import MAX_LEN_DESCRIPTION
from backend.models.job import JobSource
from backend.models.schemas import RawJob
from backend.scraping.budget import Kind, site_key
from backend.scraping.html_text import html_to_markdown
from backend.scraping.json_utils import ITEM_ERRORS, parse_posted_date, skip_item
from backend.security.sanitizer import sanitize_for_prompt

# Boards searched signed out, page by page, inside the request budget (plan.py).
PACED_SITES: frozenset[str] = frozenset(
    {"linkedin", "indeed", "google_jobs", "welcome_to_the_jungle", "glassdoor"}
)


def is_paced(source: JobSource) -> bool:
    """Is this job source a job board, searched only by the paced plan?

    Also with the page fetcher switched off: a board is then not searched at all, because
    nothing else keeps its requests inside the budget.
    """
    return source.type == "browser" and source.name in PACED_SITES


# One address per posting, without the tracking query of the card's link.
LINKEDIN_POSTING = "https://www.linkedin.com/jobs/view/{}/"
_JOB_ID = re.compile(r"/jobs/view/(?:[^/?#]*-)?(\d+)(?:[/?#]|$)")
_URN = "urn:li:jobPosting:"
# The boards whose pages are read in code, by the domain of their posting links.
READ_IN_CODE = {"linkedin.com": "linkedin"}
# Cards on a full search page: a shorter page is the last one.
PAGE_SIZES = {"linkedin": 25}
DEFAULT_PAGE_SIZE = 10


def _has_class(name: str) -> str:
    return f"contains(concat(' ', normalize-space(@class), ' '), ' {name} ')"


def _tree(page: str) -> lxml_html.HtmlElement | None:
    try:
        return lxml_html.fromstring(page)
    except (ValueError, lxml_html.etree.ParserError):
        return None


def _text(element: lxml_html.HtmlElement, xpath: str) -> str:
    return " ".join(element.xpath(f"string({xpath})").split())


def _posted_at(card: lxml_html.HtmlElement) -> datetime | None:
    """The ``datetime`` attribute is a bare day; '15 minutes ago' adds the time."""
    day = parse_posted_date(next(iter(card.xpath(".//time/@datetime")), None))
    relative = parse_posted_date(_text(card, ".//time"))
    if relative and (day is None or abs(relative - day) < timedelta(days=2)):
        return relative
    return day  # no relative text, or one that contradicts the attribute


def _job_id(card: lxml_html.HtmlElement) -> str:
    """The number of the posting: the card's own mark, else the one in its link."""
    number = (card.get("data-entity-urn") or "").removeprefix(_URN).strip()
    if number.isdigit():
        return number
    hrefs = card.xpath("self::a/@href | .//a/@href")
    return next((m[1] for href in hrefs if (m := _JOB_ID.search(href))), "")


def linkedin_cards(page: str, source_name: str = "linkedin") -> list[RawJob] | None:
    """The cards of a signed-out LinkedIn search page, or of its "more jobs" fragment."""
    tree = _tree(page)
    if tree is None:
        return None
    cards = tree.xpath(
        f"//*[{_has_class('base-search-card')} or {_has_class('job-search-card')}"
        f" or starts-with(@data-entity-urn, '{_URN}')]")
    if not cards:
        # A search without a result still shows its list or says so.
        empty = tree.xpath(
            f"//*[{_has_class('jobs-search__results-list')} or {_has_class('no-results')}]")
        return [] if empty else None
    jobs: dict[str, RawJob] = {}
    for card in cards:
        job_id, title = _job_id(card), _text(card, ".//h3")
        if not job_id or not title or job_id in jobs:
            continue
        url = LINKEDIN_POSTING.format(job_id)
        place = _text(card, f".//*[{_has_class('job-search-card__location')}]")
        try:
            jobs[job_id] = RawJob(
                external_id=f"li-{job_id}",
                title=sanitize_for_prompt(title, 300, "title"),
                company=sanitize_for_prompt(_text(card, ".//h4"), 200, "company"),
                location=sanitize_for_prompt(place, 200, "location"),
                url=url, apply_url=url, posted_at=_posted_at(card), source_name=source_name,
            )
        except ITEM_ERRORS as exc:
            skip_item(source_name, exc)
    return list(jobs.values())


def read_posting(site: str | None, page: str) -> str | None:
    """The text of a signed-out posting page with its criteria list, or None when it cannot
    be read in code."""
    tree = _tree(page) if site == "linkedin" else None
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
MEMBER_TEXT_BOX_CSS = (
    '[data-testid="expandable-text-box"]',
    '[componentkey^="JobDetails_AboutTheCompany"]',
)
# LinkedIn sends a member to another site through this address, with the target in ``url``.
_LEAVES_LINKEDIN = "/safety/go"


def _leaves_linkedin(href: str) -> bool:
    """Is this a link of LinkedIn that leads to another site?"""
    try:
        parts = urlsplit(href)
        if site_of(href) != "linkedin" or not parts.path.startswith(_LEAVES_LINKEDIN):
            return False
        target = (parse_qs(parts.query).get("url") or [""])[0]
        return bool(target) and site_of(target) != "linkedin"
    except ValueError:
        return False


def read_member_posting(page: str) -> MemberPosting | None:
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


def site_of(url: str) -> str | None:
    """The board a posting link belongs to, when its pages can be read in code."""
    try:
        return READ_IN_CODE.get(site_key(url))
    except ValueError:
        return None


_WALL = re.compile(r"""type\s*=\s*["']?password|authwall""", re.IGNORECASE)


def is_wall(site: str | None, kind: Kind, page: str) -> bool:
    """Is this page of a known board a sign-in wall served in place of the content?

    True only when all three hold: the page asks to sign in, the code reader does not find
    what the page should hold, and the page shows no other sign of that content (a link to a
    posting, or the structured data of one). A real page can carry a sign-in form too, and a
    real page whose class names changed must still go to the model, so the form alone and the
    reader alone prove nothing.
    """
    if site not in PAGE_SIZES or not _WALL.search(page):
        return False
    if kind == "enrich":
        return "JobPosting" not in page and read_posting(site, page) is None
    return "/jobs/view/" not in page and linkedin_cards(page) is None


def read_cards(site: str, page: str) -> list[RawJob] | None:
    """The jobs of a search page, or None when ``site`` has no reader or the page is not
    the one the reader knows."""
    return linkedin_cards(page) if site == "linkedin" else None


def member_posting_url(url: str) -> str | None:
    """The address at which a signed-in member opens this posting, or None when the link
    is not a posting of a known board.

    A stored link can name a country host of the board or carry the title before the
    number. The owner's session belongs to the main host, so the posting is opened there,
    by its number.
    """
    found = _JOB_ID.search(urlsplit(url).path + "/") if site_of(url) else None
    return LINKEDIN_POSTING.format(found[1]) if found else None
