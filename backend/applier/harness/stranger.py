# pyright: strict
"""Where the "Apply" button of a job page leads a visitor who is signed in nowhere.

Such a button often sends a POST, and in the applicant's browser nobody can tell whether that POST
opens the form or sends a stored profile: the site may know who sits there. So it stays refused
there (``entry_guard.py``), and the button is pressed once in another browser, which starts for
this one look without a cookie, a sign-in, a stored value or a file of the applicant. It gets the
address of the job as the search or the posting named it, not the address that his own tab shows.
So what it sends holds no profile. Only the address that the button led to comes back, and
JobPilot opens it in its own tab with a plain read, as it opens a link.

Both browsers must stand on the same job: the same address, title and main headings.
"""

from __future__ import annotations

import asyncio
import re
from typing import NamedTuple
from urllib.parse import unquote, urlsplit

from playwright.async_api import BrowserContext, Page
from playwright.async_api import Error as PlaywrightError

from backend.applier import site_policy
from backend.scraping import blocks, budget, plain_browser

from .account_flow import SIGNIN_WORDS
from .controls import APPLY, PARTNER, STORED_PROFILE
from .page_types import Snapshot, controls
from .snapshot import observe

WITHIN_S = 60.0
_LOOKS, _WAIT_S, _SETTLE_S = 24, 0.5, 2.0
# What tells a control from the others of its page, and is the same for every visitor.
MARK = r"""[e.tagName, ...['id','name','href','formaction'].map(a=>e.getAttribute(a)||''),
    (e.textContent||'').replace(/\s+/g,' ').trim() || e.value || e.getAttribute('aria-label') || '']"""
_PLACES = ("(all, mark) => all.flatMap((e, i) => JSON.stringify(" + MARK + ") === mark && "
           "e.checkVisibility() && !e.matches(':disabled') ? [i] : [])")
_LINKS = r"""all => all.filter(e => e.checkVisibility() && URL.canParse(e.href)).map(e =>
    [e.href, (e.innerText || e.getAttribute('aria-label') || '').replace(/\s+/g, ' ').trim()])"""
# The number of unread messages can stand before a title.
_HERE = r"""() => { const plain = t => (t || '').replace(/\s+/g, ' ').trim();
    return [[plain(document.title).replace(/^\(\d+\) /, ''), navigator.language],
        [...document.querySelectorAll('h1,h2')].filter(e => e.checkVisibility())
            .map(e => plain(e.textContent)).filter(Boolean)]; }"""
PRESSABLE = "a, button, input[type=submit], input[type=button], [role=button]"
# An address can itself say who reads the page, or carry his session.
_KNOWN_BY_ADDRESS = re.compile(
    r"@|/\(\w\(\w+\)\)|;\w*sess\w*=|[?&#/;](?:[^=&#/?;]*(?:token|session|auth(?!ors?=)|user|candidate|"
    r"applicant|e-?mail|login|passw|signature|ticket|jwt|invit|profile|contact)[^=&#/?;]*|"
    r"(?:\w*[_-])?(?:sid|uid|key|code))=", re.I)
# Where a click on an advertisement came from. The job page is the same without it.
_TRACKS = re.compile(r"(?:utm_\w+|\w*clid|li_fat_id|trk\w*|trackingid|_ccid)(?:=.*)?", re.I)
_EXPLAINS = re.compile(r"\W*(?:how|comment|wie)\b", re.I)  # "How to apply", in the menu
# A page on which one site hands an account to another.
_HANDS_OVER = re.compile(
    r"^https?://(?:accounts\.google|login\.microsoftonline|login\.live|appleid\.apple|(?:www\.)?facebook)\.com/|"
    r"^[^?#]*/(?:oauth2?|openid-connect|authori[sz]e|authori[sz]ation|saml2?|adfs|sso)\b", re.I)


class Here(NamedTuple):
    """The job page in the applicant's tab. It is compared, and not handed on."""

    address: str
    title: str
    language: str
    headings: frozenset[str]

    def shown_by(self, other: Here) -> bool:
        """Whether *other* is this page. It may hold more: a notice that was closed here."""
        return bool(self.headings) and self.headings <= other.headings and (
            _plain(self.address), self.title) == (_plain(other.address), other.title)


async def here(page: Page) -> Here:
    (title, language), headings = await page.evaluate(_HERE)
    return Here(page.url, title, language, frozenset(headings))


def _plain(address: str) -> str:
    """The address without the marks of an advertisement, and with the rest as it was written."""
    parts = urlsplit(address)
    return parts._replace(query="&".join(
        part for part in parts.query.split("&") if not _TRACKS.fullmatch(part))).geturl()


def shareable(address: str) -> str:
    """This address for somebody else, or "" when it may tell who the applicant is."""
    plain = _plain(address)
    parts = urlsplit(plain)
    return "" if parts.scheme not in {"http", "https"} or parts.username or (
        _KNOWN_BY_ADDRESS.search(unquote(plain))) else plain


def _asks(snap: Snapshot) -> set[str]:
    """What the page asks for, without what the site has around its pages.

    Nothing on a page with "Apply" links: it shows jobs. A single list sorts or filters them.
    """
    fields = [a for a in controls(snap) if a["kind"] in {"fill", "select"} and not a.get("around")]
    if len(fields) == 1 and fields[0]["kind"] == "select" or any(
            APPLY.search(a["label"]) and not _EXPLAINS.match(a["label"])
            and (a.get("opens_page") or a.get("link_to")) for a in controls(snap)):
        fields = []
    return {a["label"] for a in fields} | {
        f"file {n}" for n, _ in enumerate(snap["uploads"])} | {
        f"secret {n}" for n, _ in enumerate(snap["private_boxes"])}


def _may_lead_to(address: str, start: str) -> bool:
    """No site of its own rules, and no page where one site would hand an account to another."""
    return (address.startswith(("http://", "https://"))
            and site_policy.site_of(address) in {"known_system", "other"}
            and not (_HANDS_OVER.search(address)
                     and budget.site_key(address) != budget.site_key(start)))


def _way_on(links: list[tuple[str, str]], start: str) -> str:
    """The one address among the links that the press brought up which leads on, or ""."""
    links = [(address, name) for address, name in links if _may_lead_to(address, start)
             and not PARTNER.search(name) and not STORED_PROFILE.search(name)]
    for group in (
        [address for address, name in links if APPLY.search(name)],
        [address for address, name in links if SIGNIN_WORDS.fullmatch(name)],
        [address for address, _ in links if budget.site_key(address) != budget.site_key(start)],
    ):
        if group:
            return group[0] if len(set(group)) == 1 else ""
    return ""


async def _links(page: Page) -> list[tuple[str, str]]:
    found: list[list[str]] = await page.locator("a[href]").evaluate_all(_LINKS)
    return [(address, name) for address, name in found]


async def _led_to(context: BrowserContext, page: Page, before: set[str],
                  known: set[str]) -> str:
    """The address that the press led to, or a link that it showed.

    An address counts when its page asks for something that the job page did not. A page of thanks
    and a list of jobs do not.
    """
    start, last = page.url, ""
    seen: list[tuple[str, str]] = []
    for _ in range(_LOOKS):
        await asyncio.sleep(_WAIT_S)
        try:
            tabs = [tab for tab in context.pages
                    if tab.url.startswith(("http://", "https://")) and tab.url != start]
            if len(tabs) > 1:
                return ""  # One of them is an advertisement, and nobody knows which.
            if tabs:
                address, snap = tabs[0].url, await observe(tabs[0], lists=False)
                if address != last:
                    last = address  # It may be one stop of several.
                elif not _may_lead_to(address, start):
                    return ""
                elif _asks(snap) - before:
                    return address
                continue
            new = [link for link in await _links(page) if link[0] not in known]
            if new and new == seen and (address := _way_on(new, start)):
                return address
            seen = new
        except (PlaywrightError, ValueError):
            continue  # The page is changing now.
    return ""


async def leads_to(address: str, tab: Here, mark: str) -> str:
    """Where the control *mark* of the job page leads a visitor who is signed in nowhere, or "".

    *address*: the page as the search or the posting named it. *tab*: the same page as the
    applicant's tab shows it.
    """
    try:
        if not (public := shareable(address)):
            return ""
        # The wait for the one browser does not count.
        async with plain_browser.open_browser(tab.language) as context, asyncio.timeout(WITHIN_S):
            page = await context.new_page()
            answer = await page.goto(public, wait_until="load", timeout=30_000)
            if blocks.of(page.url, await page.title(), answer.status if answer else 200):
                return ""  # The site objects. Nobody tries another way in.
            await asyncio.sleep(_SETTLE_S)
            if not tab.shown_by(await here(page)):
                return ""  # Another job, or a page that only the applicant gets.
            pressable = page.locator(PRESSABLE)
            places: list[int] = await pressable.evaluate_all(_PLACES, mark)
            if len(places) != 1:
                return ""  # Several jobs with a button each.
            before = _asks(await observe(page, lists=False))
            known = {link for link, _ in await _links(page)}
            # By a script: a notice may lie over the page, and nobody answers it here.
            await pressable.nth(places[0]).evaluate("e => e.click()")
            found = await _led_to(context, page, before, known)
            if found and found != page.url:
                # It may pass on to a site that is never opened in the applicant's tab.
                await page.goto(found, wait_until="load", timeout=30_000)
                await asyncio.sleep(_SETTLE_S)
                if not _may_lead_to(page.url, public):
                    return ""
            return found
    except (TimeoutError, OSError, PlaywrightError, ValueError):
        return ""
