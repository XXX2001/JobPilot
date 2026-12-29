"""Read a posting page in the signed-in JobPilot Chrome, the way the owner would open it.

Only for a site that the owner allowed JobPilot to use with their sign-in, and only while
that Chrome runs, is signed in to the site and is not busy with a form. One page per read,
in a background tab of JobPilot's own that is closed afterwards. The page is opened and
read: nothing is clicked, typed or scrolled. The tab loads the posting only: a sign-in page,
a check page or a page of another site that the posting leads to is refused before the
request leaves.

The reads have a request budget of their own (``backend/scraping/budget.py#signed_in_key``),
apart from the signed-out requests. Nothing is done to pass for somebody else: no changed
browser signature, no proxy, no solved check. At the first sign that the site objects (a
sign-in page, a check page, HTTP 401, 403, 429 or 999) the reader stops for a day, and
says so.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from urllib.parse import urlsplit

from playwright.async_api import BrowserContext
from playwright.async_api import Error as PlaywrightError

from backend.browser import chrome, quiet, sessions
from backend.config import settings
from backend.database import AsyncSessionLocal
from backend.scraping import boards, budget
from backend.scraping.boards import MemberPosting
from backend.scraping.scrapling_fetcher import _CHALLENGE_TITLE, _SIGN_IN_PATHS
from backend.utils.time import naive_utc_now

logger = logging.getLogger(__name__)

# The board (as ``boards.site_of`` names it) and its name among the sites of the owner's
# sign-in (``backend/browser/choices.py#SITES``).
SIGN_IN_SITES = {"linkedin": "linkedin"}

READ_TIMEOUT_S = 75.0  # one read as a whole
LOAD_TIMEOUT_MS = 30_000  # for the page to answer
TEXT_WAIT_S = 20.0  # for the page to draw the description
_POLL_S = 0.5
# A Chrome that is not running or not signed in is looked at again after this long.
AWAY_RETRY_S = 300.0
# So many pages in a row without a description stop the reader like an objection: the
# layout changed, or the site shows a notice that this module does not know.
UNREADABLE_IN_A_ROW = 2
# The site refuses.
_OBJECTION_STATUS = frozenset({401, 403, 429, 999})
_GONE_STATUS = frozenset({404, 410})
_CHECK_PATHS = frozenset({"checkpoint", "sorry"})
_SIGN_IN = (_SIGN_IN_PATHS | {"signup"}) - _CHECK_PATHS

# What the path of a posting can be read in: the states of the signed-in reader for a site.
OFF = "off"  # not allowed by the owner, or the site has no reader: signed-out as before
READY = "ready"
WAIT = "wait"  # its turn comes: the wait between two reads, the daily number, a form
AWAY = "away"  # no Chrome, not signed in, or stopped after an objection: signed-out meanwhile

# Reads only: whether the description is drawn, and what else the page is.
_SIGNS = """() => {
  const box = document.querySelector('[data-testid="expandable-text-box"]');
  return {
    size: box ? (box.textContent || '').length : -1,
    title: document.title || '',
    password: !!document.querySelector('input[type="password"]'),
  };
}"""


class Objection(RuntimeError):
    """The site objects to the read. ``note`` says what it showed, without any page text."""

    def __init__(self, note: str) -> None:
        super().__init__(note)
        self.note = note


class NoAnswer(RuntimeError):
    """The page did not load: nothing is known about the posting or about the site."""


class _FormStarted(Exception):
    pass


@dataclass(frozen=True)
class Outcome:
    """How one read ended.

    ``kind``: ``read`` (``posting`` holds the text), ``no_text`` (the page shows no
    description), ``no_answer``, ``objection`` (the reader has stopped until ``until``),
    ``busy`` (a form has the Chrome) or ``away`` (no Chrome, or it is signed out).
    """

    kind: str
    posting: MemberPosting | None = None
    note: str = ""
    until: datetime | None = None
    tried: bool = False  # whether the posting itself was looked at and gave no text


def _wall(url: str) -> str:
    """What the page at this address is when it is not content, in words; else ""."""
    first = urlsplit(url).path.lower().strip("/").split("/")[0]
    if first in _CHECK_PATHS:
        return "a check page"
    return "a sign-in page" if first in _SIGN_IN else ""


def _same_site(asked: str, other: str) -> bool:
    try:
        return budget.site_key(asked) == budget.site_key(other)
    except ValueError:
        return False


def _same_posting(asked: str, shown: str) -> bool:
    """Whether the page that is shown is the posting that was asked for."""
    if not _same_site(asked, shown):
        return False
    wanted = boards._JOB_ID.search(urlsplit(asked).path)
    found = boards._JOB_ID.search(urlsplit(shown).path)
    return wanted is None or (found is not None and found.group(1) == wanted.group(1))


async def read_page(context: BrowserContext, url: str, site: str) -> MemberPosting | None:
    """Open ``url`` in a tab of its own, read the posting and close the tab.

    None when the page is not that posting or shows no description: a posting that is
    gone, or a layout that the reader does not know. Raises :class:`Objection` when the
    site objects and :class:`NoAnswer` when the page did not load.
    """
    kept_from: list[str] = []  # the pages that the tab asked for and did not get

    def refuse(address: str) -> bool:
        if _wall(address) or not _same_site(url, address):
            kept_from.append(address)
            return True
        return False

    def turned_away() -> bool:
        """Whether the posting led somewhere else. A sign-in or check page is an objection."""
        for address in kept_from:
            if wall := _wall(address):
                raise Objection(wall)
        return bool(kept_from)

    try:
        async with asyncio.timeout(READ_TIMEOUT_S), quiet.own_tab(context) as page:
            await quiet.guard_documents(context, page, refuse)
            try:
                response = await page.goto(
                    url, wait_until="domcontentloaded", timeout=LOAD_TIMEOUT_MS
                )
            except PlaywrightError:
                if not kept_from:
                    raise
                response = None  # the page that it led to was refused
            if turned_away():
                return None  # the posting leads to another site: there is nothing to read
            status = response.status if response is not None else 200
            if status in _OBJECTION_STATUS:
                raise Objection(f"HTTP {status}")
            if wall := _wall(page.url):
                raise Objection(wall)
            if status in _GONE_STATUS:
                return None
            if status >= 400:
                raise NoAnswer(f"HTTP {status}")
            loop = asyncio.get_running_loop()
            end = loop.time() + TEXT_WAIT_S
            size, signs = -2, {}
            while True:
                if wall := _wall(page.url):  # the page itself can lead there after loading
                    raise Objection(wall)
                if turned_away():
                    return None
                try:
                    found = await page.evaluate(_SIGNS)
                except PlaywrightError:
                    found = None  # the page is still loading, or it moved
                if isinstance(found, dict):
                    signs = found
                    drawn = found.get("size", -1)
                    if drawn > 0 and drawn == size:
                        break  # the description is there and no longer grows
                    size = drawn
                if loop.time() >= end:
                    # No description. A page that asks for a password or names a check
                    # in its title is the site's objection; any other page is not read.
                    if _CHALLENGE_TITLE.match(str(signs.get("title", "")).strip()):
                        raise Objection("a check page")
                    if signs.get("password") is True:
                        raise Objection("a sign-in page")
                    return None
                await asyncio.sleep(_POLL_S)
            if not _same_posting(url, page.url):
                return None
            html = await page.content()
    except (TimeoutError, PlaywrightError) as exc:
        raise NoAnswer(type(exc).__name__) from None
    return boards.read_member_posting(site, html)


class ChromePostings:
    """Posting pages read in the signed-in JobPilot Chrome, inside a budget of their own.

    ``app`` is the running application: it says whether a form has the Chrome.
    """

    def __init__(
        self,
        app: Any,
        open_chrome: Callable[
            [], AbstractAsyncContextManager[BrowserContext | None]
        ] = quiet.running_chrome,
    ) -> None:
        self.app = app
        self.open_chrome = open_chrome
        self._away_until: dict[str, float] = {}  # per site, on the budget's steady clock
        self._unreadable: dict[str, int] = {}  # per site, pages in a row without a description

    def allowed(self, url: str) -> bool:
        """Whether the owner lets JobPilot read this site's postings with their sign-in."""
        site = boards.site_of(url)
        return (
            site in SIGN_IN_SITES
            and boards.has_member_reader(site)
            and settings.CHROME_READ_DAILY > 0
            and chrome.signed_in_site_enabled(SIGN_IN_SITES[site])
        )

    async def state(self, url: str) -> str:
        """Whether a posting of this site can be read in the Chrome now: OFF, READY, WAIT
        or AWAY. Opens nothing."""
        if not self.allowed(url):
            return OFF
        site = boards.site_of(url) or ""
        held = await budget.waits(budget.signed_in_key(url))
        if held is not None:
            return AWAY if held.kind == "refused" else WAIT
        if self._away_until.get(site, 0.0) > budget._monotonic():
            return AWAY
        if quiet.busy(self.app):
            return WAIT
        async with AsyncSessionLocal() as db:
            if await quiet.handed_over(db, naive_utc_now()):
                return WAIT
        if await asyncio.to_thread(chrome.running_endpoint) is None:
            self._leave(site, AWAY_RETRY_S)
            return AWAY
        return READY

    def _leave(self, site: str, seconds: float) -> None:
        self._away_until[site] = budget._monotonic() + seconds

    async def read(self, url: str) -> Outcome:
        """Read one posting page, when the Chrome is there, signed in and free.

        Raises ``budget.BudgetWait`` when the budget of the signed-in reads allows none now.
        The grant is taken only once the Chrome is known to be usable, so a Chrome that is
        closed or signed out uses none of the day's reads.
        """
        site = boards.site_of(url) or ""
        name = SIGN_IN_SITES[site]

        def stop() -> BaseException | None:
            return _FormStarted() if quiet.busy(self.app) else None

        async with self.open_chrome() as context:
            if context is None:
                self._leave(site, AWAY_RETRY_S)
                return Outcome("away")
            session = await sessions.session_state(context, name)
            await sessions.note_state(name, session)  # the owner is told once
            if session != "signed_in":
                self._leave(site, AWAY_RETRY_S)
                return Outcome("away")
            if quiet.busy(self.app):
                return Outcome("busy")
            ticket = await budget.reserve(url, "enrich", signed_in=True)
            try:
                # The tab is closed before anybody else goes on.
                posting = await quiet.until_stopped(
                    read_page(context, url, site),
                    stop,
                    poll_s=quiet.BUSY_POLL_S,
                    expected=(Objection, NoAnswer),
                )
            except _FormStarted:
                # The form goes first. The page may have been asked for: the wait holds.
                await budget.settle(ticket, refused=False, note="a form started", answered=False)
                return Outcome("busy")
            except NoAnswer:
                await budget.settle(ticket, refused=False, note="no answer", answered=False)
                return Outcome("no_answer")
            except Objection as exc:
                return await self._stopped(ticket, site, exc.note)
        if posting is None or not posting.text:
            count = self._unreadable[site] = self._unreadable.get(site, 0) + 1
            if count >= UNREADABLE_IN_A_ROW:
                return await self._stopped(ticket, site, "pages without a description", True)
            await budget.settle(ticket, refused=False, note="no description")
            return Outcome("no_text", tried=True)
        self._unreadable[site] = 0
        await budget.settle(ticket, refused=False, note="read")
        return Outcome("read", posting)

    async def _stopped(
        self, ticket: budget.Ticket, site: str, note: str, tried: bool = False
    ) -> Outcome:
        """Record the objection: no signed-in read of this site for a day."""
        self._unreadable[site] = 0
        # Also in memory, so that the stop holds if the database cannot be written now.
        self._leave(site, budget.SIGNED_IN_STOP_S)
        until = await budget.settle(ticket, refused=True, note=note)
        return Outcome("objection", note=note, until=until, tried=tried)


__all__ = [
    "AWAY",
    "OFF",
    "READY",
    "WAIT",
    "ChromePostings",
    "NoAnswer",
    "Objection",
    "Outcome",
    "read_page",
]
