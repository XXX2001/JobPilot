"""Which sites may be opened and receive the owner's application details."""

from __future__ import annotations

import re
import weakref
from typing import Literal
from urllib.parse import parse_qs, unquote, urlsplit

from playwright.async_api import Frame, Page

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


# The job sites whose own form stands in a modal dialog over the posting, as it was read on
# the live page. Only there a page is read as "the dialog, and what stands behind it". On
# every other site a page with a modal dialog is read whole, as any page is: what such a
# page keeps behind its dialog was never looked at.
DIALOG_FORMS = frozenset({"linkedin"})
# The domain of each job site that has a notice or such a form: a host that merely bears its
# name ("linkedin.example.com") is another site.
_DOMAINS = {"linkedin": "linkedin.com"}


def own_page(url: str) -> str:
    """The job site that this page is a page of, by its domain; "" for any other page."""
    host = (urlsplit(url).hostname or "").lower().rstrip(".")
    return next((site for site, domain in _DOMAINS.items()
                 if urlsplit(url).scheme == "https" and (
                     host == domain or host.endswith("." + domain))), "")


def dialog_form(url: str) -> bool:
    """Whether this is a page of a job site whose own form stands in a modal dialog."""
    return own_page(url) in DIALOG_FORMS


# The tabs whose addresses are noted, and those that stood on another address than the own
# page of a job site that was read live.
_WATCHED: weakref.WeakSet[Page] = weakref.WeakSet()
_ELSEWHERE: weakref.WeakSet[Page] = weakref.WeakSet()


def watch(page: Page) -> None:
    """Note, from now on, each address of another site that this tab stands on.

    Taken from the tab itself and not from the looks of a driver: a link that the runner
    follows, a wait for the owner, a sign-up and a look that fails pass pages that no look
    notes. The empty tab that it starts as is of no site.
    """
    def note(frame: Frame) -> None:
        if frame.parent_frame is None and frame.url not in {"", "about:blank"} and (
                not dialog_form(frame.url)):
            _ELSEWHERE.add(page)

    if page not in _WATCHED:
        _WATCHED.add(page)
        page.on("framenavigated", note)
    note(page.main_frame)


def stood_elsewhere(page: Page) -> bool:
    """Whether a tab stood on another site. A tab that nobody watched counts as one that did."""
    return page not in _WATCHED or page in _ELSEWHERE


def by_dialog(frame: Frame) -> bool:
    """Whether a frame is read as "the dialog, and what stands behind it".

    Every place that treats a modal dialog in a special way asks here: the page reader, the
    send check, the titles above a field, the search for an upload button. A frame without
    an address of its own (``about:srcdoc``) is of the page that holds it. Every frame
    above it must be of that job site too: a frame of the site on an employer's page is the
    employer's to place, and is read as the rest of that page.
    """
    return (frame.parent_frame is not None and frame.url.startswith("about:")
            or dialog_form(frame.url)) and (
        frame.parent_frame is None or by_dialog(frame.parent_frame))


def unwrap_linkedin_redirect(href: str) -> str | None:
    """The target of a LinkedIn safety/redirect link, if it is an http(s) URL off LinkedIn."""
    return off_linkedin((parse_qs(urlsplit(href).query).get("url") or [""])[0])


def off_linkedin(target: str) -> str | None:
    """The address itself, if it is an http(s) URL off LinkedIn, in any way to write its host."""
    try:
        parts = urlsplit(target.strip().replace("\\", "/"))
        host, _ = (parts.hostname or "").rstrip("."), parts.port
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not host or "." not in host:
        return None
    return None if site_of(f"https://{host}/") == "linkedin" else target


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
