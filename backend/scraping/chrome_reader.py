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
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

from playwright.async_api import BrowserContext, Page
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
# So many pages in a row that are not a posting with a description stop the reader like an
# objection: the layout changed, or the site shows a notice that this module does not know.
UNREADABLE_IN_A_ROW = 2
# So many reads in a row without any answer (a timeout, HTTP 5xx, an error of the reader)
# pause the reader for SILENT_PAUSE_S: a site that stalls is not asked at the full pace.
SILENT_IN_A_ROW = 3
SILENT_PAUSE_S = 3600.0
# The site refuses.
_OBJECTION_STATUS = frozenset({401, 403, 429, 999})
_GONE_STATUS = frozenset({404, 410})
_CHECK_PATHS = frozenset({"checkpoint", "sorry"})
_SIGN_IN = (_SIGN_IN_PATHS | {"signup"}) - _CHECK_PATHS

# How the posting pages of a site can be read in the signed-in Chrome now.
OFF = "off"  # not allowed by the owner, or the site has no reader: signed-out as before
READY = "ready"
WAIT = "wait"  # its own pace: the wait between two reads, or the day's number is used
BUSY = "busy"  # a form has the Chrome, or was just left to the owner: signed-out meanwhile
AWAY = "away"  # no Chrome, not signed in, or stopped after an objection: signed-out meanwhile

# Reads only: whether the description is drawn, and what else the page is. The arguments
# are the selector of the text box and of the block whose text box is not the description.
_SIGNS = """([box, apart]) => {
  const found = [...document.querySelectorAll(box)].find((e) => !e.closest(apart));
  return {
    size: found ? (found.textContent || '').length : -1,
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


class Gone(RuntimeError):
    """The site answered that this posting does not exist (HTTP 404 or 410)."""


class _FormStarted(Exception):
    pass


@dataclass(frozen=True)
class Outcome:
    """How one read ended.

    ``kind``: ``read`` (``posting`` holds the text), ``no_text`` (the posting is gone, or
    the page shows no description), ``no_answer``, ``objection`` (the reader has stopped
    until ``until``), ``cut`` (a form started during the read), ``busy`` (a form has the
    Chrome: nothing was opened) or ``away`` (no Chrome, or it is signed out: nothing was
    opened).
    """

    kind: str
    posting: MemberPosting | None = None
    note: str = ""
    until: datetime | None = None
    tried: bool = False  # whether this counts as a try of the posting itself


@dataclass(frozen=True)
class _Away:
    until: float  # on the budget's steady clock
    why: str  # for the owner, after the name of the site
    stopped_until: datetime | None = None  # set after an objection


def _wall(url: str) -> str:
    """What the page at this address is when it is not content, in words; else ""."""
    first = urlsplit(url).path.lower().strip("/").split("/")[0]
    if first in _CHECK_PATHS:
        return "a check page"
    return "a sign-in page" if first in _SIGN_IN else ""


def _authorized(asked: str, other: str) -> bool:
    """Whether a document navigation to ``other`` stays on the exact signed-in host that was
    asked for. ``budget.site_key`` folds the country domains of a board and ignores the scheme
    and the port, so it must not stand in for this security boundary: the owner's session lives
    on one host, over https. A navigation is authorised only for the same host (case-folded),
    the https scheme and the default port; a look-alike host, an unexpected port or a
    cross-site redirect is refused."""
    want, got = urlsplit(asked), urlsplit(other)
    want_host = (want.hostname or "").lower().rstrip(".")
    got_host = (got.hostname or "").lower().rstrip(".")
    if not want_host or not got_host:
        return False
    try:
        odd_port = got.port not in (None, 443)
    except ValueError:  # a port that is not a number
        return False
    return got.scheme == "https" and got_host == want_host and not odd_port


def _same_posting(asked: str, shown: str) -> bool:
    """Whether the page that is shown is the posting that was asked for."""
    wanted, found = boards.member_posting_url(asked), boards.member_posting_url(shown)
    return wanted is not None and wanted == found


async def _read_tab(context: BrowserContext, page: Page, url: str, site: str) -> str | None:
    """Load the posting in ``page`` and return its HTML once the description is drawn.
    None when the page is not that posting or shows no description."""
    kept_from: list[str] = []  # the pages that the tab asked for and did not get

    def refuse(address: str) -> bool:
        if _wall(address) or not _authorized(url, address):
            kept_from.append(address)
            return True
        return False

    def turned_away() -> bool:
        """Whether the posting led somewhere else. A sign-in or check page is an objection."""
        for address in kept_from:
            if wall := _wall(address):
                raise Objection(wall)
        return bool(kept_from)

    await quiet.guard_documents(context, page, refuse)
    try:
        response = await page.goto(url, wait_until="domcontentloaded", timeout=LOAD_TIMEOUT_MS)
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
        raise Gone(f"HTTP {status}")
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
            found = await page.evaluate(_SIGNS, list(boards.MEMBER_TEXT_BOX_CSS[site]))
        except PlaywrightError:
            found = None  # the page is still loading, or it moved
        if isinstance(found, dict):
            signs = found
            drawn = found.get("size", -1)
            if drawn > 0 and drawn == size:
                break  # the description is there and no longer grows
            size = drawn
        if loop.time() >= end:
            # No description. A page that asks for a password or names a check in its
            # title is the site's objection; any other page is not read.
            if _CHALLENGE_TITLE.match(str(signs.get("title", "")).strip()):
                raise Objection("a check page")
            if signs.get("password") is True:
                raise Objection("a sign-in page")
            return None
        await asyncio.sleep(_POLL_S)
    if not _same_posting(url, page.url):
        return None
    return await page.content()


async def read_page(
    context: BrowserContext, url: str, site: str, seen: list[str] | None = None
) -> MemberPosting | None:
    """Open ``url`` in a tab of its own, read the posting and close the tab.

    None when the page is not that posting or shows no description: the posting leads
    elsewhere, or the layout is one that the reader does not know. Raises
    :class:`Objection` when the site objects, :class:`Gone` when the posting does not exist
    and :class:`NoAnswer` when the page did not load.

    ``seen`` receives the note of an objection as soon as it is found, before the tab is
    closed: a caller that ends the read at that moment still learns of it.
    """
    try:
        async with asyncio.timeout(READ_TIMEOUT_S), quiet.own_tab(context) as page:
            try:
                html = await _read_tab(context, page, url, site)
            except Objection as objection:
                if seen is not None:
                    seen.append(objection.note)
                raise
    except (TimeoutError, PlaywrightError) as exc:
        raise NoAnswer(type(exc).__name__) from None
    return boards.read_member_posting(site, html) if html is not None else None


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
        self._away: dict[str, _Away] = {}  # per site: why the reader cannot be used now
        self._unreadable: dict[str, int] = {}  # per site, pages in a row without a description
        self._silent: dict[str, int] = {}  # per site, reads in a row without an answer
        # Per site, a stop that could not be written to the budget row yet.
        self._unsaved: dict[str, tuple[budget.Ticket, str]] = {}

    def allowed(self, url: str) -> bool:
        """Whether the owner lets JobPilot read this site's postings with their sign-in."""
        site = boards.site_of(url)
        return (
            site in SIGN_IN_SITES
            and boards.has_member_reader(site)
            and settings.CHROME_READ_DAILY > 0
            and chrome.signed_in_site_enabled(SIGN_IN_SITES[site])
        )

    def away(self, url: str) -> tuple[str, datetime | None] | None:
        """Why this site's postings cannot be read in the Chrome now, as far as the last
        look says, and until when if the site objected. None when nothing is known against
        it. Opens nothing and asks nothing."""
        held = self._away.get(boards.site_of(url) or "")
        if held is None or held.until <= budget._monotonic():
            return None
        return held.why, held.stopped_until

    async def held_by_a_form(self) -> bool:
        """Whether a form is being filled or was just left to the owner."""
        if quiet.busy(self.app):
            return True
        async with AsyncSessionLocal() as db:
            return await quiet.handed_over(db, naive_utc_now())

    async def state(self, url: str) -> str:
        """Whether a posting of this site can be read in the Chrome now: OFF, READY, WAIT,
        BUSY or AWAY. Opens nothing."""
        address = boards.member_posting_url(url)
        if not self.allowed(url) or address is None:
            return OFF
        site = boards.site_of(url) or ""
        await self._save_stop(site)
        held = await budget.waits(budget.signed_in_key(address))
        if held is not None:
            return AWAY if held.kind == "refused" else WAIT
        if self.away(url) is not None:
            return AWAY
        if await self.held_by_a_form():
            return BUSY
        if await asyncio.to_thread(chrome.running_endpoint) is None:
            self._leave(site, AWAY_RETRY_S, "the JobPilot Chrome is not running")
            return AWAY
        return READY

    def _leave(
        self, site: str, seconds: float, why: str, stopped_until: datetime | None = None
    ) -> None:
        self._away[site] = _Away(budget._monotonic() + seconds, why, stopped_until)

    async def read(self, url: str) -> Outcome:
        """Read one posting page, when the Chrome is there, signed in and free.

        Raises ``budget.BudgetWait`` when the budget of the signed-in reads allows none now.
        The grant is taken only once the Chrome is known to be usable, so a Chrome that is
        closed or signed out uses none of the day's reads. The posting is opened on the
        board's main host, by its number: that is where the owner's session is.
        """
        site = boards.site_of(url) or ""
        name = SIGN_IN_SITES[site]
        address = boards.member_posting_url(url)
        if address is None:
            return Outcome("away")
        seen: list[str] = []  # an objection that the read found, also when it was then cut

        def stop() -> BaseException | None:
            return _FormStarted() if quiet.busy(self.app) else None

        async with self.open_chrome() as context:
            if context is None:
                self._leave(site, AWAY_RETRY_S, "the JobPilot Chrome is not running")
                return Outcome("away")
            session = await sessions.session_state(context, name)
            await sessions.note_state(name, session)  # the owner is told once
            if session != "signed_in":
                self._leave(site, AWAY_RETRY_S, "the JobPilot Chrome is not signed in there")
                return Outcome("away")
            if await self.held_by_a_form():
                return Outcome("busy")
            ticket = await budget.reserve(address, "enrich", signed_in=True)
            try:
                # The read's tab is closed before this goes on.
                posting = await quiet.until_stopped(
                    read_page(context, address, site, seen),
                    stop,
                    poll_s=quiet.BUSY_POLL_S,
                    expected=(Objection, NoAnswer, Gone),
                )
            except _FormStarted:
                if seen:  # the site objected just before the form started
                    return await self._stopped(ticket, site, seen[0])
                # The page may have been asked for: the wait between two reads holds.
                await budget.settle(ticket, refused=False, note="a form started", answered=False)
                return Outcome("cut")
            except NoAnswer:
                return await self._silence(ticket, site, "no answer", tried=False)
            except Gone:
                # The site answered, about this posting only.
                await budget.settle(ticket, refused=False, note="gone")
                return Outcome("no_text", tried=True)
            except Objection as exc:
                return await self._stopped(ticket, site, exc.note)
            except Exception as exc:  # noqa: BLE001 - the same posting must not be reopened for ever
                logger.warning("Posting reader: %s failed: %s", site, type(exc).__name__)
                return await self._silence(ticket, site, "the reader failed", tried=True)
        self._silent[site] = 0
        if posting is None or not posting.text:
            count = self._unreadable[site] = self._unreadable.get(site, 0) + 1
            if count >= UNREADABLE_IN_A_ROW:
                return await self._stopped(ticket, site, "pages without a description", True)
            await budget.settle(ticket, refused=False, note="no description")
            return Outcome("no_text", tried=True)
        self._unreadable[site] = 0
        await budget.settle(ticket, refused=False, note="read")
        return Outcome("read", posting)

    async def _silence(
        self, ticket: budget.Ticket, site: str, note: str, *, tried: bool
    ) -> Outcome:
        """A read without an answer. Several in a row pause the reader."""
        count = self._silent[site] = self._silent.get(site, 0) + 1
        if count >= SILENT_IN_A_ROW:
            self._silent[site] = 0
            self._leave(site, SILENT_PAUSE_S, "its pages did not load in the JobPilot Chrome")
        await budget.settle(ticket, refused=False, note=note, answered=False)
        return Outcome("no_answer", tried=tried)

    async def _stopped(
        self, ticket: budget.Ticket, site: str, note: str, tried: bool = False
    ) -> Outcome:
        """Record the objection: no signed-in read of this site for a day."""
        self._unreadable[site] = 0
        until = budget._now() + timedelta(seconds=budget.SIGNED_IN_STOP_S)
        # In memory first, so that the stop holds if the database cannot be written now.
        self._leave(site, budget.SIGNED_IN_STOP_S, f"showed {note} in the JobPilot Chrome", until)
        self._unsaved[site] = (ticket, note)
        await self._save_stop(site)
        return Outcome("objection", note=note, until=until, tried=tried)

    async def _save_stop(self, site: str) -> None:
        """Write a stop to the budget row, so that it holds across a restart. A write that
        fails is tried again at the next look; the stop holds in memory meanwhile."""
        unsaved = self._unsaved.get(site)
        if unsaved is None:
            return
        held = self._away.get(site)
        if held is None or held.until <= budget._monotonic():
            self._unsaved.pop(site, None)  # the day is over: there is nothing left to keep
            return
        ticket, note = unsaved
        try:
            await budget.settle(ticket, refused=True, note=note, stop=True)
        except Exception as exc:  # noqa: BLE001 - the stop is kept in memory and written later
            logger.warning(
                "Posting reader: the stop for %s is not saved yet: %s", site, type(exc).__name__
            )
            return
        self._unsaved.pop(site, None)


__all__ = [
    "AWAY",
    "BUSY",
    "OFF",
    "READY",
    "WAIT",
    "ChromePostings",
    "Gone",
    "NoAnswer",
    "Objection",
    "Outcome",
    "read_page",
]
