"""LinkedIn guest job search: a logged-out GET returns an HTML fragment of ten job cards.

No account, no cookies (spec D7). There is no ETag: each poll asks for the jobs
posted in a time window, newest first, page by page (at most ``MAX_PAGES``),
and the store diffs by ID. Cards carry no
description. Sustained polling of this endpoint is not proven: anything that is
not a card list counts as blocked so the poller backs off.
"""

from __future__ import annotations

import re
from datetime import datetime

import httpx

from backend.models.schemas import RawJob
from backend.scraping.boards import linkedin_cards
from backend.scraping.sources.base import Config, PollResult, SourceError, send_logged_out
from backend.utils.time import naive_utc_now

URL = "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"
USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64; rv:130.0) Gecko/20100101 Firefox/130.0"
_CARD = 'data-entity-urn="urn:li:jobPosting:'
MIN_WINDOW_S = 1800
MAX_WINDOW_S = 86400
PAGE_SIZE = 10  # cards per request; the endpoint takes no page-size parameter
MAX_PAGES = 5


def _window_seconds(last_scraped_at: datetime | None) -> int:
    """Twice the gap since the last poll, so a late or failed poll loses nothing."""
    if last_scraped_at is None:
        return MAX_WINDOW_S  # never polled: seed with the widest window
    gap = (naive_utc_now() - last_scraped_at).total_seconds()
    return int(max(MIN_WINDOW_S, min(2 * gap, MAX_WINDOW_S)))


_NO_MARKUP = re.compile(r"<!DOCTYPE[^>]*>|<!--.*?-->", re.IGNORECASE | re.DOTALL)


async def _page(
    client: httpx.AsyncClient, cfg: Config, window_s: int, start: int
) -> tuple[list[RawJob], bool]:
    """The jobs of one page, none when the window holds nothing (more), and whether it is full."""
    # Redirects are not followed: the only one this endpoint sends is the authwall.
    r = await send_logged_out(
        client,
        "GET",
        URL,
        page=True,
        params={
            "keywords": str(cfg["keywords"]),
            "location": str(cfg["location"]),
            "f_TPR": f"r{window_s}",
            "sortBy": "DD",
            "start": start,
        },
        headers={"User-Agent": USER_AGENT},
    )

    status = r.status_code
    if status in (403, 429, 999):
        raise SourceError("blocked", f"HTTP {status}")
    if 300 <= status < 400:
        raise SourceError("blocked", f"HTTP {status} -> {r.headers.get('location', '')[:100]}")
    if status != 200:
        raise SourceError("transient", f"HTTP {status}")

    # An empty window comes back as "" or as a bare ``<!DOCTYPE html><!---->``.
    body = _NO_MARKUP.sub("", r.text).strip()
    if not body:
        return [], False  # nothing (more) posted in the window
    jobs = linkedin_cards(body, "linkedin_guest")
    if not jobs:
        # A login or challenge page: nothing in it may be read as jobs.
        raise SourceError("blocked", "HTTP 200 without job cards")
    return jobs, r.text.count(_CARD) >= PAGE_SIZE


async def poll(
    client: httpx.AsyncClient,
    cfg: Config,
    etag: str | None,
    last_scraped_at: datetime | None,
) -> PollResult:
    # A page that fails fails the whole poll: nothing is stored, the poller backs
    # off, and the next window (twice the gap) covers what this one would have.
    window_s = _window_seconds(last_scraped_at)
    jobs: list[RawJob] = []
    for page in range(MAX_PAGES):
        batch, full = await _page(client, cfg, window_s, page * PAGE_SIZE)
        jobs += batch
        if not full:
            return PollResult(jobs=jobs)
    return PollResult(jobs=jobs, truncated=True)  # the window was not read to its end
