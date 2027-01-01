"""The signed-out search address of each job board."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import quote_plus

from backend.scraping.site_prompts import GOOGLE_DOMAINS, INDEED_DOMAINS


@dataclass(frozen=True)
class Query:
    keyword: str
    location: str = ""
    country: str = "fr"  # a 2-letter code
    max_age_days: int | None = None
    page: int = 1


def _linkedin(q: Query) -> str:
    url = f"https://www.linkedin.com/jobs/search/?keywords={quote_plus(q.keyword)}"
    if q.location:
        url += f"&location={quote_plus(q.location)}"
    if q.max_age_days is not None:
        url += f"&f_TPR=r{q.max_age_days * 86400}&sortBy=DD"
    return url + (f"&start={(q.page - 1) * 25}" if q.page > 1 else "")


def _indeed(q: Query) -> str:
    domain = INDEED_DOMAINS.get(q.country, f"{q.country}.indeed.com")
    url = f"https://{domain}/jobs?q={quote_plus(q.keyword)}&l={quote_plus(q.location)}"
    if q.max_age_days is not None:
        url += f"&fromage={q.max_age_days}"
    return url + (f"&start={(q.page - 1) * 10}" if q.page > 1 else "")


def _google(q: Query) -> str:
    """Google shows one page of jobs (udm=8) and has no address for a second one."""
    domain = GOOGLE_DOMAINS.get(q.country, "www.google.com")
    words = quote_plus(f"{q.keyword} emplois {q.location}") if q.keyword else "jobs"
    url = f"https://{domain}/search?q={words}&udm=8"
    if q.max_age_days is None:
        return url
    spans = {"today": 1, "3days": 3, "week": 7}
    span = next((name for name, days in spans.items() if q.max_age_days <= days), "month")
    return f"{url}&chips=date_posted:{span}"


def _wttj(q: Query) -> str:
    url = (
        f"https://www.welcometothejungle.com/en/jobs?query={quote_plus(q.keyword)}"
        f"&refinementList[offices.country_reference_code][0]={q.country.upper()}"
    )
    return url + (f"&page={q.page}" if q.page > 1 else "")


def _glassdoor(q: Query) -> str:
    """No date in the address: the age limit is applied to what was read."""
    page = f"_IP{q.page}" if q.page > 1 else ""
    return (
        f"https://www.glassdoor.fr/Emploi/emplois{page}.htm?suggestChosen=false"
        f"&clickSource=searchBtn&typedKeyword={quote_plus(q.keyword)}"
        "&locT=N&locId=0&jobType=all"
    )


SEARCH_URLS: dict[str, Callable[[Query], str]] = {
    "linkedin": _linkedin,
    "indeed": _indeed,
    "google_jobs": _google,
    "welcome_to_the_jungle": _wttj,
    "glassdoor": _glassdoor,
}
