# pyright: basic
"""Signed-out page reader for the job boards: one plain HTTP request, then code or a model.

Every request needs a grant of the site's request budget (``backend/scraping/budget.py``) and
reports its answer to it. A refusal is reported to the caller without another attempt.

A page whose structure is known is read in code (``backend/scraping/boards.py``). For any
other page the HTML is cleaned and the writing model extracts the jobs in one call.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Mapping
from html import unescape
from urllib.parse import urlsplit

from lxml import etree  # pyright: ignore[reportAttributeAccessIssue] - lxml has no stubs
from lxml import html as lxml_html
from markdownify import markdownify
from scrapling.fetchers import Fetcher

from backend.defaults import MAX_LEN_DESCRIPTION, MAX_SCRAPLING_CONTENT_CHARS
from backend.llm import usage
from backend.llm.base import LLMClient
from backend.models.schemas import RawJob
from backend.scraping import boards, budget
from backend.scraping.json_utils import extract_json_from_text, parse_jobs_from_json
from backend.scraping.site_prompts import CONTENT_SELECTORS, EXTRACTION_PROMPT, LINK_HINTS
from backend.security.sanitizer import sanitize_for_prompt

logger = logging.getLogger(__name__)

_MAX_POSTING_CHARS = 20_000
_NOISE = "//script|//style|//nav|//footer|//header|//noscript|//svg|//iframe"
_KEPT_ATTRIBUTES = frozenset({"href", "class", "data-job-id", "data-entity-urn"})
_POSTING_PROMPT = """Extract the FULL job description from the page content below. Include all \
sections: responsibilities, requirements, qualifications, benefits, etc. Return ONLY the job \
description text, no JSON, no markdown formatting. If the page holds no job description, return \
an empty answer.

Page content:
"""


class SiteBlocked(RuntimeError):
    """The site refused a plain request; the caller must record the refusal."""


# The whole title or its first part: "Security Check Officer" is a job, not a challenge.
CHALLENGE_TITLE = re.compile(
    r"(?:just a moment|attention required|access denied|security check|unusual traffic"
    r"|are you a robot|verify (?:that )?you are (?:a )?human|human verification|"
    r"pardon our interruption|blocked|request blocked|un instant|un moment|"
    r"v[ée]rification de s[ée]curit[ée]|acc[èe]s (?:refus[ée]|interdit)|"
    r"[êe]tes[- ]vous un robot|einen moment|zugriff verweigert|sicherheits[üu]berpr[üu]fung)"
    r"[\s.!?…]*(?:$|[-|:–])",
    re.IGNORECASE,
)
SIGN_IN_PATHS = {
    "sorry", "authwall", "checkpoint", "login", "signin", "sign-in", "uas", "connexion"}


def _is_refusal(status: int, url: str, html: str) -> bool:
    """Recognise refusal pages without treating ordinary body text as a challenge."""
    if status >= 400 and status not in (404, 410):
        return True  # Also when the site only has a fault: another browser would not repair it.
    if set(urlsplit(url).path.lower().split("/")[1:2]) & SIGN_IN_PATHS:
        return True
    title = re.search(r"<title\b[^>]*>(.*?)</title\s*>", html, re.IGNORECASE | re.DOTALL)
    if title and CHALLENGE_TITLE.match(unescape(title.group(1)).strip()):
        return True
    return "/httpservice/retry/enablejs" in html and not re.search(
        r"\bid\s*=\s*['\"](?:search|rso)['\"]", html, re.IGNORECASE
    )


def page_text(html: str, site: str = "") -> str:
    """The page as short Markdown for the model: the results block only, without scripts,
    menus and most attributes."""
    try:
        root = lxml_html.fromstring(html)
    except (etree.ParserError, ValueError) as exc:
        logger.warning("Page of %s cannot be parsed: %s", site, exc)
        return html[:MAX_SCRAPLING_CONTENT_CHARS]
    if selectors := CONTENT_SELECTORS.get(site):
        found = next(filter(None, map(root.cssselect, selectors)), None)
        if found:
            root = found[0]
        else:
            logger.warning("%s: no content selector matches; the whole page is read", site)
    for element in root.xpath(_NOISE.replace("//", ".//")):
        element.drop_tree()
    for element in root.iter(etree.Element):
        share = element.get("data-share-url")  # Google's link to a job; Markdown keeps only href
        if share and not element.get("href"):
            element.tag = "a"
            element.set("href", share)
        for name in set(element.attrib) - _KEPT_ATTRIBUTES:
            del element.attrib[name]
    text = markdownify(
        etree.tostring(root, encoding="unicode", method="html"), heading_style="ATX",
        strip=["img"])
    text = re.sub(r"[ \t]+", " ", re.sub(r"\n{3,}", "\n\n", text))
    return text[:MAX_SCRAPLING_CONTENT_CHARS]


def _get(url: str) -> tuple[int, str, str, Mapping[str, str]]:
    """One GET: (status, final address, HTML, headers). No forged Google referer and no
    repeated attempt; the request still carries scrapling's usual Chrome signature."""
    page = Fetcher.get(url, stealthy_headers=False, retries=1)
    return page.status, page.url, page.html_content or "", getattr(page, "headers", None) or {}


class ScraplingFetcher:
    """Reads one board page per call: a plain signed-out request, then code or one model call."""

    def __init__(self, llm_client: LLMClient) -> None:
        self._llm = llm_client

    async def read_listing(self, html: str, site: str = "", url: str = "") -> list[RawJob]:
        """The jobs of a fetched search page. An empty list is a page that was read and holds
        no job; a page that cannot be read raises."""
        jobs = boards.read_cards(site, html)
        if jobs is not None:
            return jobs
        if site in boards.PAGE_SIZES:
            # The reader's class names no longer match the site's page: say so, loudly.
            logger.warning("%s: the search page was not recognised by the code reader; the model "
                           "reads it instead (%d bytes)", site, len(html))
        text = page_text(html, site).strip() if html else ""
        if not text:
            raise RuntimeError(f"No readable content at {url}")
        prompt = EXTRACTION_PROMPT.format(hint=LINK_HINTS.get(site, ""), page=text)
        with usage.purpose("search page"):
            answer = extract_json_from_text(await self._llm.generate_text(prompt))
        if answer is None:
            raise RuntimeError(f"The model's answer for {url} holds no job list")
        return parse_jobs_from_json(answer, source_url=url, source_name="scrapling")

    async def read_posting(self, html: str, site: str | None = None) -> str:
        """The description on a fetched posting page, or "" when there is none."""
        text = boards.read_posting(site, html)
        if text is not None:
            return text
        if site:
            logger.warning("%s: the posting page was not recognised by the code reader; the model "
                           "reads it instead (%d bytes)", site, len(html))
        page = page_text(html).strip() if html else ""
        if not page:
            return ""
        with usage.purpose("posting text"):
            answer = await self._llm.generate_text(_POSTING_PROMPT + page[:_MAX_POSTING_CHARS])
        return sanitize_for_prompt(answer or "", MAX_LEN_DESCRIPTION, "description").strip()

    async def fetch_page(self, url: str, site: str = "", kind: budget.Kind = "search") -> str:
        """Fetch signed-out HTML once, inside the site's request budget.

        Raises ``budget.BudgetWait`` without a request when the site may not be asked now,
        and SiteBlocked when the site refuses. The answer is reported to the budget: a
        refusal stops the site for ``Retry-After`` or for the back-off.
        """
        ticket = await budget.reserve(url, kind)
        try:
            status, final_url, html, headers = await asyncio.to_thread(_get, url)
        except Exception:
            # No answer: the request may still have reached the site, so the wait applies,
            # and earlier refusals are not forgiven.
            await budget.settle(ticket, refused=False, note="no answer", answered=False)
            raise
        await budget.charge(ticket, final_url)  # a redirect to another site asked that one too
        wall = status < 400 and boards.is_wall(site, kind, html)
        refused = wall or _is_refusal(status, final_url, html)
        await budget.settle(
            ticket, refused=refused,
            retry_after=budget.retry_after_seconds(headers) if refused else None,
            note="a sign-in page" if wall else f"HTTP {status}",
        )
        if refused:
            what = ("answered with a sign-in page" if wall
                    else f"refused the plain request (HTTP {status})")
            raise SiteBlocked(f"{urlsplit(final_url).hostname or urlsplit(url).hostname} {what}")
        return html
