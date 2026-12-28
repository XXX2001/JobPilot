"""Recognises the same job found twice and keeps the better link."""

from __future__ import annotations

import hashlib
import re
from urllib.parse import urlsplit

from backend.models.schemas import RawJob

_COUNTRY_DOMAINS = (
    "com", "fr", "de", "co.uk", "es", "it", "nl", "be", "ca", "ch", "at", "pl",
    "com.au", "co.nz", "sg", "co.za", "in", "com.br",
)
_AGGREGATORS = {"linkedin.com", "indeed.com"} | {
    # adzuna: a job board that other boards link to; JobPilot has no Adzuna source of its own.
    f"{name}.{suffix}" for name in ("glassdoor", "adzuna") for suffix in _COUNTRY_DOMAINS
}
_ATS_HOSTS = {
    "greenhouse.io", "lever.co", "ashbyhq.com", "smartrecruiters.com",
    "myworkdayjobs.com", "myworkdaysite.com", "workable.com", "recruitee.com",
    "teamtailor.com", "personio.com", "personio.de", "icims.com", "taleo.net",
    "bamboohr.com", "jobvite.com", "breezy.hr", "successfactors.com", "successfactors.eu",
}


def is_aggregator(url: str | None) -> bool:
    """Recognise aggregator hosts without accepting look-alike domains."""
    try:
        host = urlsplit(url or "").hostname or ""
    except ValueError:
        return False
    return host in {"google.com", "www.google.com"} or any(
        host == domain or host.endswith("." + domain) for domain in _AGGREGATORS
    )


def better_link(current: str | None, new: str | None, new_source: str = "") -> bool:
    """Fill a missing link, or upgrade an aggregator link to an employer form."""
    if not new:
        return False
    if not current:
        return True
    if not is_aggregator(current) or is_aggregator(new):
        return False
    try:
        parsed = urlsplit(new)
        host = parsed.hostname or ""
    except ValueError:
        return False
    if not host or parsed.scheme not in {"http", "https"}:
        return False
    return new_source in {"greenhouse", "ashby", "smartrecruiters", "lever"} or any(
        host == domain or host.endswith("." + domain) for domain in _ATS_HOSTS
    )


def dedup_key(company: str | None, title: str | None, location: str | None) -> str:
    """The one cross-source identity hash: md5 of normalized ``company|title|city``.

    Lowercased, whitespace runs collapsed, stripped — so every caller (batch
    runner, manual search, monitor) agrees on the same ``Job.dedup_hash``. Only
    the first comma-separated token of the location counts: sources spell the
    rest differently (``Paris, France`` / ``Paris, Île-de-France, France`` /
    ``Paris, A8, FR``).
    """
    # ponytail: city = text before the first comma. Same title in Paris, France
    # and Paris, Texas at one company merges; "Paris (75)" does not match "Paris".
    # Normalise through a gazetteer if either shows up.
    def _norm(s: str | None) -> str:
        return re.sub(r"\s+", " ", (s or "").lower()).strip()
    city = (location or "").split(",")[0]
    return hashlib.md5(f"{_norm(company)}|{_norm(title)}|{_norm(city)}".encode()).hexdigest()


class JobDeduplicator:
    """Deduplicates jobs by normalized (company, title, location) MD5 hash."""

    def _make_key(self, job: RawJob) -> str:
        """Normalize and hash: company + title + location."""
        return dedup_key(job.company, job.title, job.location)

    def deduplicate(self, jobs: list[RawJob]) -> list[RawJob]:
        """Keep job with longer description when duplicates found."""
        seen: dict[str, RawJob] = {}
        for job in jobs:
            key = self._make_key(job)
            if key not in seen:
                seen[key] = job
            else:
                kept, dropped = seen[key], job
                if len(job.description or "") > len(kept.description or ""):
                    kept, dropped = job, kept
                if better_link(kept.apply_url or kept.url, dropped.apply_url or dropped.url,
                               dropped.source_name):
                    kept = kept.model_copy(update={
                        "apply_url": dropped.apply_url or dropped.url,
                        "apply_method": dropped.apply_method or "external",
                    })
                seen[key] = kept
        return list(seen.values())
