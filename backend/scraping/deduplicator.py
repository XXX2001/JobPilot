"""Recognises the same job found twice and keeps the better link."""

from __future__ import annotations

import hashlib
import re
from urllib.parse import urlsplit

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


# In brackets after the city: how the job is worked, or a postcode. "Remote (Spain)" is a place.
_NOT_THE_CITY = re.compile(
    r"\((?:\d[\dAB]{1,4}|on-?site|sur site|sur place|pr[ée]sentiel|hybride?|remote|"
    r"[àa] distance|t[ée]l[ée]travail|vor ort)\)\s*$", re.IGNORECASE)


def dedup_key(company: str | None, title: str | None, location: str | None) -> str:
    """The one cross-source identity hash: md5 of normalized ``company|title|city``.

    Lowercased, whitespace runs collapsed, stripped — so every caller (batch
    runner, manual search, monitor) agrees on the same ``Job.dedup_hash``. Only
    the first comma-separated token of the location counts: sources spell the
    rest differently (``Paris, France`` / ``Paris, Île-de-France, France`` /
    ``Paris, A8, FR``), and a work mode or a postcode in brackets after it is no part of the
    place (``Paris (On-site)``, ``Paris (75)``).
    """
    # ponytail: city = text before the first comma. Same title in Paris, France
    # and Paris, Texas at one company merges. Normalise through a gazetteer if it shows up.
    def _norm(s: str | None) -> str:
        return re.sub(r"\s+", " ", (s or "").lower()).strip()
    city = _NOT_THE_CITY.sub("", (location or "").split(",")[0].strip())
    return hashlib.md5(f"{_norm(company)}|{_norm(title)}|{_norm(city)}".encode()).hexdigest()
