"""Indeed mobile GraphQL API: one POST returns the jobs published in a time window.

There is no ETag: each poll asks for the last N hours and the store diffs by ID.

HEADERS, LANGUAGES and the job-search query fields are vendored from
python-jobspy 1.4.1 (jobspy/indeed/constant.py),
Copyright (c) 2023 Cullen Watson, MIT License — https://github.com/speedyapply/JobSpy
"""

from __future__ import annotations

import json
import math
from datetime import datetime
from typing import Any, cast
from urllib.parse import urlparse

import httpx
from pydantic import Field

from backend.models.schemas import RawJob
from backend.scraping.html_text import html_to_markdown
from backend.scraping.sources.base import (
    Config,
    EpochMs,
    Ident,
    Item,
    Link,
    PollResult,
    Short,
    SourceError,
    Title,
    classify_response,
    description,
    read_jobs,
    send_logged_out,
)
from backend.security.sanitizer import sanitize_for_prompt
from backend.utils.time import naive_utc_now

URL = "https://apis.indeed.com/graphql"
LIMIT = 100  # the API's page cap; a full page means the window overflowed
MAX_WINDOW_HOURS = 72

# --- vendored from python-jobspy 1.4.1 (MIT) ---------------------------------
# The api key is the public one shipped in Indeed's iOS app, not a secret of ours.
HEADERS = {
    "content-type": "application/json",
    "indeed-api-key": "161092c2017b5bbab13edb12461a62d5a833871e7cad6d9d475304573de67ac8",
    "accept": "application/json",
    "accept-language": "en-US,en;q=0.9",
    "user-agent": (
        "Mozilla/5.0 (iPhone; CPU iPhone OS 16_6_1 like Mac OS X) AppleWebKit/605.1.15 "
        "(KHTML, like Gecko) Mobile/15E148 Indeed App 193.1"
    ),
    "indeed-app-info": "appv=193.1; appid=com.indeed.jobsearch; osv=16.6.1; os=ios; dtype=phone",
}

# Country code -> language of the indeed-locale header (default "en").
LANGUAGES = {
    "AR": "es", "AT": "de", "BE": "nl", "BR": "pt", "CH": "de", "CL": "es", "CN": "zh",
    "CO": "es", "CR": "es", "CZ": "cs", "DE": "de", "DK": "da", "EC": "es", "ES": "es",
    "FI": "fi", "FR": "fr", "GR": "el", "HU": "hu", "ID": "id", "IL": "he", "IT": "it",
    "JP": "ja", "KR": "ko", "LU": "fr", "MA": "fr", "MX": "es", "NL": "nl", "NO": "nb",
    "PA": "es", "PE": "es", "PL": "pl", "PT": "pt", "RO": "ro", "SE": "sv", "TH": "th",
    "TR": "tr", "TW": "zh", "UA": "uk", "UY": "es", "VE": "es", "VN": "vi",
}  # fmt: skip
SUBDOMAINS = {"MY": "malaysia", "GB": "uk", "US": "www"}  # others use the country code

# jobspy's query cut down to the fields stored, plus indeedApply (apply method);
# sorted by date and filtered on dateOnIndeed instead of jobspy's RELEVANCE.
QUERY = """
query GetJobData {{
    jobSearch(
        what: {what}
        location: {{where: {where}, radius: {radius}, radiusUnit: KILOMETERS}}
        limit: {limit}
        sort: DATE
        filters: [{{ date: {{ field: "dateOnIndeed", start: "{hours}h" }} }}]
    ) {{
        pageInfo {{ nextCursor }}
        results {{
            job {{
                key
                title
                sourceEmployerName
                dateOnIndeed
                description {{ html }}
                location {{ countryCode admin1Code city }}
                employer {{ name }}
                indeedApply {{ scopes }}
                recruit {{ viewJobUrl }}
            }}
        }}
    }}
}}
"""
# --- end vendored -------------------------------------------------------------


def _window_hours(cfg: Config, last_scraped_at: datetime | None) -> int:
    """Hours to ask for: the configured window, widened to cover any downtime."""
    hours = int(cfg.get("window_hours") or 2)
    if last_scraped_at is not None:
        gap = (naive_utc_now() - last_scraped_at).total_seconds() / 3600
        hours = max(hours, math.ceil(gap))
    return max(1, min(hours, MAX_WINDOW_HOURS))


def _is_external(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return bool(host) and host != "indeed.com" and not host.endswith(".indeed.com")


class _Html(Item):
    html: str = ""


class _Employer(Item):
    name: Short = ""


class _Place(Item):
    city: str = ""
    region: str = Field(default="", alias="admin1Code")
    country: str = Field(default="", alias="countryCode")


class _Apply(Item):
    scopes: list[Any] = []


class _Recruit(Item):
    url: Link = Field(default="", alias="viewJobUrl")


class _Job(Item):
    key: Ident
    title: Title
    source_employer: Short = Field(default="", alias="sourceEmployerName")
    published: EpochMs = Field(default=None, alias="dateOnIndeed")
    description: _Html = _Html()
    location: _Place = _Place()
    employer: _Employer = _Employer()
    indeed_apply: _Apply = Field(default=_Apply(), alias="indeedApply")
    recruit: _Recruit = _Recruit()


class _Result(Item):
    job: _Job


def _read(result: object, country: str) -> RawJob:
    job = _Result.model_validate(result).job
    url = f"https://{SUBDOMAINS.get(country, country.lower())}.indeed.com/viewjob?jk={job.key}"
    external = job.recruit.url if _is_external(job.recruit.url) else ""
    place = (job.location.city, job.location.region, job.location.country)
    return RawJob(
        external_id=f"in-{job.key}" if job.key else "", title=job.title,
        company=job.employer.name or job.source_employer,
        location=sanitize_for_prompt(", ".join(filter(None, place)), 200, "location"),
        description=description(html_to_markdown(job.description.html)),
        url=url, apply_url=external or url,
        apply_method="indeed_apply" if job.indeed_apply.scopes and not external else "external",
        posted_at=job.published, source_name="indeed", country=country,
    )


async def poll(
    client: httpx.AsyncClient,
    cfg: Config,
    etag: str | None,
    last_scraped_at: datetime | None,
) -> PollResult:
    country = str(cfg.get("country") or "FR").upper()
    headers = HEADERS | {
        "indeed-co": country,
        "indeed-locale": f"{LANGUAGES.get(country, 'en')}-{country}",
    }
    # json.dumps quotes and escapes: a search term cannot break out of its string.
    query = QUERY.format(
        what=json.dumps(str(cfg["what"]), ensure_ascii=False),
        where=json.dumps(str(cfg["where"]), ensure_ascii=False),
        radius=int(cfg.get("radius_km") or 30),
        limit=LIMIT,
        hours=_window_hours(cfg, last_scraped_at),
    )
    r = await send_logged_out(client, "POST", URL, headers=headers, json={"query": query})

    classify_response(r)  # 401 (app key revoked) -> auth
    try:
        body = r.json()
        if body.get("errors"):
            raise SourceError("transient", f"GraphQL errors: {str(body['errors'])[:200]}")
        results: object = body["data"]["jobSearch"]["results"]
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise SourceError("transient", f"unexpected body: {type(exc).__name__}") from exc
    if not isinstance(results, list):
        raise SourceError("transient", "unexpected body: results is not a list")

    found = cast(list[object], results)
    jobs = read_jobs("indeed", found, lambda result: _read(result, country))
    return PollResult(jobs=jobs, truncated=len(found) >= LIMIT)


