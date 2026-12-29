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
from html import unescape
from typing import TYPE_CHECKING
from urllib.parse import quote_plus, urlsplit

from backend.llm import usage
from backend.defaults import MAX_LEN_DESCRIPTION, MAX_SCRAPLING_CONTENT_CHARS
from backend.models.schemas import RawJob
from backend.scraping import boards, budget
from backend.scraping.json_utils import extract_json_from_text, parse_jobs_from_json
from backend.scraping.site_prompts import (
    EXTRACTION_PROMPTS,
    SITE_CONTENT_SELECTORS,
    google_domain,
    indeed_domain,
)
from backend.security.sanitizer import sanitize_for_prompt

if TYPE_CHECKING:
    from backend.llm.base import LLMClient

logger = logging.getLogger(__name__)

_MAX_CONTENT_CHARS = MAX_SCRAPLING_CONTENT_CHARS


class SiteBlocked(RuntimeError):
    """The site refused a plain request; the caller must record the refusal."""


# The whole title or its first part: "Security Check Officer" is a job, not a challenge.
_CHALLENGE_TITLE = re.compile(
    r"(?:just a moment|attention required|access denied|security check|unusual traffic"
    r"|are you a robot|verify (?:that )?you are (?:a )?human|human verification|"
    r"pardon our interruption|blocked|request blocked|un instant|un moment|"
    r"v[ée]rification de s[ée]curit[ée]|acc[èe]s (?:refus[ée]|interdit)|"
    r"[êe]tes[- ]vous un robot|einen moment|zugriff verweigert|sicherheits[üu]berpr[üu]fung)"
    r"[\s.!?…]*(?:$|[-|:–])",
    re.IGNORECASE,
)
_SIGN_IN_PATHS = {"sorry", "authwall", "checkpoint", "login", "signin", "sign-in", "uas", "connexion"}


def _is_refusal(status: int, url: str, html: str) -> bool:
    """Recognise refusal pages without treating ordinary body text as a challenge."""
    if status >= 400 and status not in (404, 410):
        return True  # Also when the site only has a fault: another browser would not repair it.
    if set(urlsplit(url).path.lower().split("/")[1:2]) & _SIGN_IN_PATHS:
        return True
    title = re.search(r"<title\b[^>]*>(.*?)</title\s*>", html, re.IGNORECASE | re.DOTALL)
    if title and _CHALLENGE_TITLE.match(unescape(title.group(1)).strip()):
        return True
    return "/httpservice/retry/enablejs" in html and not re.search(
        r"\bid\s*=\s*['\"](?:search|rso)['\"]", html, re.IGNORECASE
    )


class ScraplingFetcher:
    """Reads one board page per call: a plain signed-out request, then code or one model call."""

    def __init__(self, llm_client: "LLMClient") -> None:
        self._llm = llm_client
        self._selector_miss_counts: dict[str, int] = {}

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def scrape_job_listings(
        self,
        url: str,
        keywords: list[str],
        max_jobs: int = 20,  # noqa: ARG002 - kept for callers; a page is read whole
        site: str | None = None,
        location: str = "",
        country_code: str = "",
        max_age_days: int | None = None,
        page: int = 1,
    ) -> list[RawJob]:
        """Fetch one search page and return its jobs.

        ``page`` is 1-indexed. Page > 1 is best-effort: not every site
        supports pagination cleanly (see ``_build_search_url``).

        Raises ``budget.BudgetWait`` when the site may not be asked now, SiteBlocked on a
        refusal, and another exception when the page could not be fetched or read. An empty
        list means the page was read and holds no job.
        """
        site = site or ""
        search_url = self._build_search_url(
            base_url=url, site=site, keywords=keywords,
            location=location, country_code=country_code,
            max_age_days=max_age_days, page=page,
        )
        html = await self.fetch_page(search_url, site=site)
        return await self.read_listing(html, site=site, url=search_url)

    async def read_listing(self, html: str, site: str = "", url: str = "") -> list[RawJob]:
        """The jobs of a fetched search page: read in code when the board's structure is
        known, else extracted by the writing model in one call."""
        if not html:
            raise RuntimeError(f"Empty page from {url}")
        jobs = boards.read_cards(site, html, url)
        if jobs is not None:
            logger.info("[Tier 1] %d job(s) read in code — site=%s", len(jobs), site)
            return jobs
        if site in boards.PACED_SITES and boards.has_card_reader(site):
            # The reader's class names no longer match the site's page: say so, loudly.
            logger.warning(
                "[Tier 1] %s: the search page was not recognised by the code reader; "
                "the model reads it instead (%d bytes)", site, len(html),
            )
        else:
            logger.info("[Tier 1] no code reader for site=%s, asking the model", site)
        cleaned = self._clean_html(html, site=site)
        if not cleaned:
            raise RuntimeError(f"No readable content at {url}")
        logger.info(
            "[Tier 1] cleaned HTML → %d chars (%.1f%% of raw) — site=%s",
            len(cleaned), 100.0 * len(cleaned) / max(len(html), 1), site,
        )
        raw_text = await self._extract_jobs(cleaned, site=site)
        parsed = extract_json_from_text(raw_text)
        if parsed is None:
            raise RuntimeError(f"The model's answer for {url} holds no job list")
        jobs = parse_jobs_from_json(parsed, source_url=url, source_name="scrapling")
        logger.info("[Tier 1] DONE — site=%s extracted %d jobs (url=%s)", site, len(jobs), url)
        return jobs

    async def read_posting(self, html: str, site: str | None = None) -> str:
        """The description on a fetched posting page: read in code when the structure is
        known, else extracted by the writing model. "" when neither finds one."""
        text = boards.read_posting(site, html)
        if text is not None:
            logger.info("[Tier 1] posting read in code (%d chars) — site=%s", len(text), site)
            return text
        if site:
            logger.warning(
                "[Tier 1] %s: the posting page was not recognised by the code reader; "
                "the model reads it instead (%d bytes)", site, len(html),
            )
        cleaned = self._clean_html(html)
        if not cleaned.strip():
            return ""
        prompt = (
            "Extract the FULL job description from the page content below. "
            "Include all sections: responsibilities, requirements, qualifications, benefits, etc. "
            "Return ONLY the job description text, no JSON, no markdown formatting. "
            "If the page holds no job description, return an empty answer.\n\n"
            f"Page content:\n{cleaned[:20000]}"
        )
        with usage.purpose("posting text"):
            answer = (await self._llm.generate_text(prompt) or "").strip()
        return sanitize_for_prompt(answer, MAX_LEN_DESCRIPTION, "description").strip()

    async def fetch_page(
        self,
        url: str,
        site: str = "",
        kind: str = "search",
    ) -> str:
        """Fetch signed-out HTML once, inside the site's request budget.

        Raises ``budget.BudgetWait`` without a request when the site may not be asked now,
        and SiteBlocked when the site refuses. The answer is reported to the budget: a
        refusal stops the site for ``Retry-After`` or for the back-off.
        """
        ticket = await budget.reserve(url, kind)

        def _fetch_sync() -> tuple[int, str, str, object]:
            from scrapling.fetchers import Fetcher  # type: ignore

            # No forged Google referer (scrapling's default headers) and no repeated attempt.
            # The request still carries scrapling's usual Chrome signature.
            page = Fetcher.get(url, stealthy_headers=False, retries=1)
            return page.status, page.url, page.html_content or "", getattr(page, "headers", None)

        try:
            status, final_url, html, headers = await asyncio.get_running_loop().run_in_executor(
                None, _fetch_sync
            )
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
            host = urlsplit(final_url).hostname or urlsplit(url).hostname or "Site"
            what = "answered with a sign-in page" if wall else f"refused the plain request (HTTP {status})"
            raise SiteBlocked(f"{host} {what}")
        logger.info("[Tier 1] fetched %d bytes from %s", len(html), url)
        return html

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    def _build_search_url(
        self,
        base_url: str,
        site: str,
        keywords: list[str],
        location: str = "",
        country_code: str = "",
        max_age_days: int | None = None,
        page: int = 1,
    ) -> str:
        """Build a keyword-aware search URL for the given site.

        Falls back to base_url if no template is defined for the site.
        country_code is a 2-letter ISO code (e.g. 'fr', 'gb').
        max_age_days limits results to jobs posted within the last N days.
        page is 1-indexed. Pagination support varies per adapter:

        * LinkedIn — ``&start={N}`` (25 jobs per page)
        * Indeed — ``&start={N}`` (10 jobs per page)
        * WTTJ — ``&page={N}`` (algolia pagination, 1-indexed)
        * Glassdoor — ``_IP{N}.htm`` page suffix (1-indexed; brittle)
        * Google Jobs — no clean public pagination; ``page`` is ignored.
          The ``udm=8`` SERP only ever shows one page of cards. (KNOWN GAP)
        """
        kw = quote_plus(" ".join(keywords)) if keywords else ""
        loc = quote_plus(location) if location else ""
        cc = (country_code or "fr").lower()
        page = max(1, int(page))

        if site == "linkedin":
            # LinkedIn f_TPR: r86400=24h, r604800=week, r2592000=month.
            # Pagination: &start=25, 50, … (25 jobs per page).
            params = f"keywords={kw}"
            if loc:
                params += f"&location={loc}"
            if max_age_days is not None:
                seconds = max_age_days * 86400
                params += f"&f_TPR=r{seconds}&sortBy=DD"
            if page > 1:
                params += f"&start={(page - 1) * 25}"
            return f"https://www.linkedin.com/jobs/search/?{params}"

        if site == "indeed":
            # Pagination: &start=10, 20, … (10 jobs per page).
            domain = indeed_domain(cc)
            url = f"https://{domain}/jobs?q={kw}&l={loc}"
            if max_age_days is not None:
                url += f"&fromage={max_age_days}"
            if page > 1:
                url += f"&start={(page - 1) * 10}"
            return url

        if site == "google_jobs":
            # Google Jobs SERP (udm=8) does not expose a pagination param
            # that survives the SERP layout. We accept `page` for API
            # symmetry but always fetch page 1 — see docstring KNOWN GAP.
            domain = google_domain(cc)
            query = quote_plus(f"{' '.join(keywords)} emplois {location}") if keywords else "jobs"
            url = f"https://{domain}/search?q={query}&udm=8"
            if max_age_days is not None:
                # Google Jobs: chips=date_posted:today/3days/week/month
                if max_age_days <= 1:
                    url += "&chips=date_posted:today"
                elif max_age_days <= 3:
                    url += "&chips=date_posted:3days"
                elif max_age_days <= 7:
                    url += "&chips=date_posted:week"
                else:
                    url += "&chips=date_posted:month"
            return url

        if site == "welcome_to_the_jungle":
            # WTTJ uses Algolia pagination via &page= (1-indexed).
            url = (
                f"https://www.welcometothejungle.com/en/jobs?query={kw}"
                f"&refinementList[offices.country_reference_code][0]={cc.upper()}"
            )
            if page > 1:
                url += f"&page={page}"
            return url

        if site == "glassdoor":
            # Glassdoor web UI does not reliably support date URL params.
            # Recency filtering is handled by the post-scrape date filter instead.
            # Pagination: Glassdoor swaps `.htm` for `_IP{N}.htm` (1-indexed).
            base = (
                f"https://www.glassdoor.fr/Emploi/emplois"
            )
            suffix = f"_IP{page}.htm" if page > 1 else ".htm"
            return (
                f"{base}{suffix}"
                f"?suggestChosen=false&clickSource=searchBtn&typedKeyword={kw}&locT=N&locId=0&jobType=all"
            )

        # Unknown site — return base_url unchanged
        logger.debug("[Tier 1] no search URL template for site=%s — using base_url", site)
        return base_url

    def _clean_html(self, html: str, site: str = "") -> str:
        """Strip raw HTML to LLM-friendly markdown (~5-15 KB from ~500 KB).

        Steps:
        1. Parse with lxml
        2. Optionally scope to site-specific content container
        3. Remove noise tags (script, style, nav, footer, etc.)
        4. Strip most attributes (keep href, class, data-job-id, data-entity-urn)
        5. Convert to markdown via markdownify
        6. Collapse whitespace
        7. Truncate to _MAX_CONTENT_CHARS
        """
        try:
            from lxml import etree  # type: ignore
            from lxml.html import fromstring  # type: ignore
            from markdownify import markdownify  # type: ignore
        except ImportError as exc:
            logger.error("[Tier 1] requires lxml and markdownify: %s", exc)
            return html[:_MAX_CONTENT_CHARS]

        try:
            root = fromstring(html)
        except Exception as exc:
            logger.warning("[Tier 1] lxml parse error: %s — falling back to raw truncation", exc)
            return html[:_MAX_CONTENT_CHARS]

        # Step 2: scope to content container if selector defined
        content_selector = SITE_CONTENT_SELECTORS.get(site)
        if content_selector:
            matched_sel = None
            for sel in (s.strip() for s in content_selector.split(",")):
                try:
                    from cssselect import GenericTranslator  # type: ignore
                    xpath = GenericTranslator().css_to_xpath(sel)
                    nodes = root.xpath(xpath)
                    if nodes:
                        root = nodes[0]
                        matched_sel = sel
                        break
                except Exception:
                    continue
            if matched_sel:
                logger.info("[Tier 1] scoped to selector %r — site=%s", matched_sel, site)
                self._selector_miss_counts[site] = 0
            else:
                self._selector_miss_counts[site] = self._selector_miss_counts.get(site, 0) + 1
                logger.warning(
                    "[Tier 1] content selector matched no nodes for site=%s "
                    "(miss #%d) — using full page",
                    site, self._selector_miss_counts[site],
                )

        # Step 3: remove noise tags
        _NOISE_TAGS = {"script", "style", "nav", "footer", "header", "noscript", "svg", "iframe"}
        removed = 0
        for tag in _NOISE_TAGS:
            for elem in root.findall(f".//{tag}"):
                parent = elem.getparent()
                if parent is not None:
                    parent.remove(elem)
                    removed += 1
        logger.debug("[Tier 1] removed %d noise elements — site=%s", removed, site)

        # Step 4a: promote data-share-url to href for Google Jobs
        # markdownify only preserves href; data-* attributes are lost in markdown.
        if site == "google_jobs":
            for elem in root.iter():
                share_url = elem.get("data-share-url")
                if share_url and not elem.get("href"):
                    elem.tag = "a"
                    elem.set("href", share_url)

        # Step 4b: strip non-essential attributes
        _KEEP_ATTRS = {"href", "class", "data-job-id", "data-entity-urn"}
        for elem in root.iter():
            attribs = dict(elem.attrib)
            for attr in attribs:
                if attr not in _KEEP_ATTRS:
                    del elem.attrib[attr]

        # Step 5: convert to markdown
        try:
            html_str = etree.tostring(root, encoding="unicode", method="html")
            md = markdownify(html_str, heading_style="ATX", strip=["img"])
        except Exception as exc:
            logger.warning("[Tier 1] markdownify failed: %s — using raw text", exc)
            md = root.text_content() if hasattr(root, "text_content") else ""

        # Step 6: collapse whitespace
        md = re.sub(r"\n{3,}", "\n\n", md)
        md = re.sub(r"[ \t]+", " ", md)

        # Step 7: truncate
        result = md[:_MAX_CONTENT_CHARS]
        if len(md) > _MAX_CONTENT_CHARS:
            logger.info(
                "[Tier 1] truncated content from %d to %d chars — site=%s",
                len(md), _MAX_CONTENT_CHARS, site,
            )
        return result

    async def _extract_jobs(self, cleaned_content: str, site: str = "") -> str:
        """Call the LLM with an extraction-only prompt and return raw text response."""
        prompt_template = EXTRACTION_PROMPTS.get(site) or EXTRACTION_PROMPTS["default"]
        prompt = prompt_template.format(cleaned_content=cleaned_content)
        logger.debug("[Tier 1] extraction prompt length: %d chars — site=%s", len(prompt), site)
        with usage.purpose("search page"):
            return await self._llm.generate_text(prompt)

    def _parse_and_sanitize(self, raw_text: str, source_url: str = "") -> list[RawJob]:
        """Parse LLM output into RawJob list. Kept as public method for testability."""
        parsed = extract_json_from_text(raw_text)
        return parse_jobs_from_json(parsed, source_url=source_url, source_name="scrapling")


__all__ = ["ScraplingFetcher", "SiteBlocked"]
