"""Which sites may be opened and receive the owner's application details."""

import re
from typing import Literal
from urllib.parse import parse_qs, unquote, urlsplit

from backend.browser.chrome import signed_in_site_enabled
from backend.scraping.site_prompts import INDEED_DOMAINS

Site = Literal["linkedin", "indeed", "wttj", "known_system", "other"]

KNOWN_SYSTEMS = frozenset({
    "greenhouse.io", "lever.co", "ashbyhq.com", "smartrecruiters.com",
    "myworkday.com", "myworkdayjobs.com", "myworkdaysite.com", "workable.com",
    "recruitee.com", "teamtailor.com", "personio.com", "personio.de", "icims.com",
    "taleo.net", "bamboohr.com", "jobvite.com", "breezy.hr", "successfactors.com",
    "successfactors.eu", "sapsf.com", "sapsf.eu",
})

# The sites used only in the owner's session, and the only domains that are really theirs.
_GENUINE = {
    "linkedin": frozenset({"linkedin.com", "lnkd.in"}),
    "indeed": frozenset({"indeed.com", *INDEED_DOMAINS.values()}),
    "wttj": frozenset({"welcometothejungle.com", "wttj.co"}),
}


def _normalise_host(host: str) -> str:
    if not isinstance(host, str):
        return ""
    try:
        host = unquote(host, errors="strict").encode("idna").decode("ascii").lower()
        host = host.removesuffix(".")
        if not re.fullmatch(r"[a-z0-9._-]+", host) or not all(host.split(".")):
            return ""
        return host
    except (ValueError, UnicodeError):
        return ""


def _host(url: str) -> str:
    """Return the browser's host, or an empty string when it is unclear.

    urlsplit drops tabs, line breaks and leading spaces, as a browser does.
    """
    if not isinstance(url, str):
        return ""
    try:
        parts = urlsplit(url.replace("\\", "/"))
        if parts.scheme not in {"http", "https"}:
            return ""
        parts.port  # Check malformed and out-of-range ports too.
        return _normalise_host(parts.hostname or "")
    except (ValueError, UnicodeError):
        return ""


def _under(host: str, suffix: str) -> bool:
    return host == suffix or host.endswith("." + suffix)


def site_of(url: str) -> Site:
    host = _host(url)
    if any(_under(host, suffix) for suffix in KNOWN_SYSTEMS):
        return "known_system"
    labels = set(host.split("."))
    if "linkedin" in labels or _under(host, "lnkd.in"):
        return "linkedin"
    if "indeed" in labels:
        return "indeed"
    if labels & {"welcometothejungle", "wttj"}:
        return "wttj"
    return "other"


def unwrap_linkedin_redirect(href: str) -> str | None:
    """The target of a LinkedIn safety/redirect link, if it is an http(s) URL off LinkedIn."""
    target = (parse_qs(urlsplit(href).query).get("url") or [""])[0]
    host = (urlsplit(target).hostname or "").lower()
    if urlsplit(target).scheme not in ("http", "https") or not host:
        return None
    return None if host == "linkedin.com" or host.endswith(".linkedin.com") else target


def may_automate(url: str) -> bool:
    host = _host(url)
    if not host:
        return False
    site = site_of(url)
    if site in _GENUINE:
        return signed_in_site_enabled(site) and any(
            _under(host, suffix) for suffix in _GENUINE[site])
    return True


def landed_on_blocked_site(url: str) -> bool:
    """For the page a link really led to: a short link or a redirect hides its target."""
    return site_of(url) in _GENUINE and not may_automate(url)


class BlockedSite(RuntimeError):
    """The link led to a site JobPilot does not use; the message is for the owner."""


def refuse_blocked_site(url: str) -> None:
    if landed_on_blocked_site(url):
        raise BlockedSite(owner_message(url))


def owner_message(url: str) -> str:
    name = {
        "linkedin": "LinkedIn", "indeed": "Indeed", "wttj": "Welcome to the Jungle",
    }.get(site_of(url), "this site")
    return f"JobPilot does not open {name}. Paste the employer's application link."


def may_type_here(frame_url: str, *, apply_url: str, reached: set[str]) -> bool:
    """about:blank/srcdoc frames give False; the caller passes the parent's URL.

    reached = hosts opened by the posting's own apply button.
    """
    host = _host(frame_url)
    if not host or urlsplit(frame_url.replace("\\", "/")).scheme != "https":
        return False
    if not may_automate(frame_url):
        return False
    # Indeed's form is on another of its hosts (smartapply.indeed.com) than its posting.
    site = site_of(frame_url)
    if site in _GENUINE and site == site_of(apply_url) and may_automate(apply_url):
        return True
    same = host.removeprefix("www.")
    allowed = {_host(apply_url).removeprefix("www.")}
    allowed.update(_normalise_host(value).removeprefix("www.") for value in reached)
    return same in (allowed - {""}) or any(_under(host, suffix) for suffix in KNOWN_SYSTEMS)
