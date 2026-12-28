"""Lever public postings API: one conditional GET returns the whole board."""

from __future__ import annotations

from datetime import datetime
from urllib.parse import quote

import httpx

from backend.models.schemas import RawJob
from backend.scraping.html_text import html_to_markdown
from backend.scraping.sources.base import (
    ADAPTERS,
    ITEM_ERRORS,
    PollResult,
    SourceError,
    classify_response,
    send_logged_out,
    skip_item,
)
from backend.scraping.sources.indeed import _from_epoch_ms
from backend.security.sanitizer import sanitize_for_prompt, sanitize_url

URLS = {
    "global": "https://api.lever.co/v0/postings/{slug}?mode=json",
    "eu": "https://api.eu.lever.co/v0/postings/{slug}?mode=json",
}
MAX_DESCRIPTION = 20000


def _locations(item: dict) -> list[str]:
    """Primary location first: only the text before the first comma identifies a job."""
    categories = item.get("categories") or {}
    places = [categories.get("location"), *(categories.get("allLocations") or [])]
    return list(dict.fromkeys(str(place).strip() for place in places if place))


def _salary(item: dict) -> dict:
    """RawJob salary fields; numbers only for yearly amounts, the text for any."""
    pay = item.get("salaryRange") or {}
    low, high, interval = pay.get("min"), pay.get("max"), str(pay.get("interval") or "")
    if low is None and high is None:
        return {}
    amounts = "-".join(str(amount) for amount in (low, high) if amount is not None)
    text = " ".join(part for part in (amounts, str(pay.get("currency") or ""), interval) if part)
    fields: dict = {"salary_text": sanitize_for_prompt(text, 100, "salary")}
    if interval.startswith("per-year"):
        fields |= {
            key: int(amount)
            for key, amount in (("salary_min", low), ("salary_max", high))
            if amount is not None
        }
    return fields


async def poll(
    client: httpx.AsyncClient,
    cfg: dict,
    etag: str | None,
    last_scraped_at: datetime | None,
) -> PollResult:
    region = cfg.get("region") or "global"
    if region not in URLS:
        raise SourceError("transient", "unknown Lever region")
    slug = cfg["slug"]
    headers = {"If-None-Match": etag} if etag else {}
    r = await send_logged_out(client, "GET", URLS[region].format(slug=quote(str(slug), safe="")), headers=headers)
    if r.status_code == 304:
        return PollResult(not_modified=True, etag=etag)
    classify_response(r)
    try:
        items = r.json()
    except ValueError as exc:
        raise SourceError("transient", f"unexpected body: {type(exc).__name__}") from exc
    if not isinstance(items, list):
        raise SourceError("transient", "unexpected body: postings is not a list")

    jobs = []
    for item in items:
        if not isinstance(item, dict) or item.get("id") is None or not item.get("text"):
            continue
        try:
            parts = [str(item.get("descriptionPlain") or "").strip()]
            for section in item.get("lists") or []:
                parts.extend([
                    str(section.get("text") or "").strip(),
                    html_to_markdown(str(section.get("content") or "")).strip(),
                ])
            parts.append(str(item.get("salaryDescriptionPlain") or "").strip())
            parts.append(str(item.get("additionalPlain") or "").strip())
            places = _locations(item)
            url = sanitize_url(str(item.get("hostedUrl") or ""))
            created = item.get("createdAt")
            jobs.append(RawJob(
                external_id=str(item["id"]),
                title=sanitize_for_prompt(str(item["text"]).strip(), 300, "title"),
                company=sanitize_for_prompt(str(slug), 200, "company"),
                location=sanitize_for_prompt(", ".join(places), 200, "location"),
                # The country is that of the primary location: with several, it would
                # hide a job that is also open in the owner's country.
                country=str(item.get("country") or "") if len(places) < 2 else "",
                **_salary(item),
                description=sanitize_for_prompt(
                    "\n\n".join(part for part in parts if part), MAX_DESCRIPTION, "description"
                ),
                url=url,
                apply_url=sanitize_url(str(item.get("applyUrl") or "")) or url,
                posted_at=_from_epoch_ms(created) if not isinstance(created, bool) else None,
                source_name="lever",
            ))
        except ITEM_ERRORS as exc:
            skip_item("lever", exc)
    return PollResult(jobs=jobs, etag=r.headers.get("etag"))


ADAPTERS["lever"] = poll
