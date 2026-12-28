"""Greenhouse job board API: one conditional GET returns the whole board."""

from __future__ import annotations

import html
from datetime import datetime
from urllib.parse import quote

import httpx

from backend.models.schemas import RawJob
from backend.scraping.html_text import html_to_markdown
from backend.scraping.json_utils import _parse_posted_date
from backend.scraping.sources.base import (
    ADAPTERS,
    ITEM_ERRORS,
    PollResult,
    SourceError,
    classify_response,
    send_logged_out,
    skip_item,
)
from backend.security.sanitizer import sanitize_for_prompt, sanitize_url

URL = "https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true"
MAX_DESCRIPTION = 20000  # RawJob.description limit


async def poll(
    client: httpx.AsyncClient,
    cfg: dict,
    etag: str | None,
    last_scraped_at: datetime | None,
) -> PollResult:
    slug = cfg["slug"]
    # The ETag goes back verbatim, W/ prefix included: the strong form gets a 200.
    headers = {"If-None-Match": etag} if etag else {}
    r = await send_logged_out(client, "GET", URL.format(slug=quote(str(slug), safe="")), headers=headers)

    if r.status_code == 304:
        return PollResult(not_modified=True, etag=etag)
    classify_response(r)
    try:
        items = r.json()["jobs"]
    except (ValueError, KeyError, TypeError) as exc:
        raise SourceError("transient", f"unexpected body: {type(exc).__name__}") from exc
    if not isinstance(items, list):
        raise SourceError("transient", "unexpected body: jobs is not a list")

    jobs = []
    for item in items:
        if not isinstance(item, dict) or item.get("id") is None or not item.get("title"):
            continue
        try:
            url = sanitize_url(str(item.get("absolute_url") or ""))
            description = html_to_markdown(html.unescape(str(item.get("content") or "")))
            jobs.append(
                RawJob(
                    external_id=str(item["id"]),
                    title=sanitize_for_prompt(str(item["title"]).strip(), 300, "title"),
                    company=sanitize_for_prompt(
                        str(item.get("company_name") or slug), 200, "company"
                    ),
                    location=sanitize_for_prompt(
                        str((item.get("location") or {}).get("name") or ""), 200, "location"
                    ),
                    description=sanitize_for_prompt(description, MAX_DESCRIPTION, "description"),
                    url=url,
                    apply_url=url,
                    posted_at=_parse_posted_date(item.get("first_published")),
                    source_name="greenhouse",
                )
            )
        except ITEM_ERRORS as exc:
            skip_item("greenhouse", exc)
    return PollResult(jobs=jobs, etag=r.headers.get("etag"))


ADAPTERS["greenhouse"] = poll
