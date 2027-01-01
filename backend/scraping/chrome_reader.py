"""Read a posting or a results page in the signed-in JobPilot Chrome, as the owner opens it.

Only for a site that the owner allowed JobPilot to use with their sign-in, and only while
that Chrome runs, is signed in to the site and is not busy with a form. One page per read,
in a background tab of JobPilot's own that is closed afterwards. The page is opened and
read: nothing is clicked, typed or scrolled. The tab loads the site only: a sign-in page,
a check page or a page of another site that the address leads to is refused before the
request leaves.

Results pages are searched here only for the sites in ``CHROME_SEARCH_SITES`` (none by
default), from a time of the day that differs each day, and only for a place whose code on
the site is known: with the bare word "France" LinkedIn searched India.

The reads have a request budget of their own (``backend/scraping/budget.py#signed_in_key``),
apart from the signed-out requests. Nothing is done to pass for somebody else: no changed
browser signature, no proxy, no solved check. At the first sign that the site objects (a
sign-in page, a check page, HTTP 401, 403, 429 or 999) the reader stops for a day, and
says so.
"""

from __future__ import annotations

import asyncio
import logging
import random
from collections.abc import Callable, Coroutine
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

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
# The results page: its text has to stay the same this long before it is read.
RESULTS_WAIT_S = 30.0
RESULTS_STILL_S = 3.0
# The day's searches start at a time drawn between these hours, and none starts after the
# last one. A day that was missed in the morning is searched later the same day.
SEARCH_FROM_H, SEARCH_START_BY_H, SEARCH_UNTIL_H = 8.0, 15.0, 20.0
RESULTS_AGE_DAYS = 7  # without an age limit of the owner: a daily search needs no more
# Each one was seen live: the results page showed jobs of that country only.
PLACE_CODES = {"linkedin": {"france": "105015875", "greece": "104677530"}}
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


# The same for a results page: how much text it shows.
_PAGE_SIGNS = """() => ({
  size: document.body ? document.body.innerText.length : 0,
  title: document.title || '',
  password: !!document.querySelector('input[type="password"]'),
})"""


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
    page: str = ""  # the results page that was read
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


def results_url(site: str, keyword: str, place: str, max_age_days: int | None, page: int) -> str:
    """The address of one search on the site's signed-in results page, or "" when the
    place has no known code there."""
    code = PLACE_CODES.get(site, {}).get(place.strip().lower())
    if not code or not keyword.strip():
        return ""
    query = {
        "keywords": keyword.strip(), "geoId": code,
        "f_TPR": f"r{(max_age_days or RESULTS_AGE_DAYS) * 86400}", "sortBy": "DD",
    }
    if page > 1:
        query["start"] = str((page - 1) * boards.PAGE_SIZE[site])
    return "https://www.linkedin.com/jobs/search-results/?" + urlencode(query)


def _same_search(asked: str, shown: str) -> bool:
    """Whether the page that is shown is a results page for the words that were asked for."""
    want, got = urlsplit(asked), urlsplit(shown)
    words = parse_qs(got.query).get("keywords")
    return got.path.rstrip("/") in ("/jobs/search", "/jobs/search-results") and (
        words is None or words == parse_qs(want.query).get("keywords")
    )


def _local_now() -> datetime:
    return budget._now().replace(tzinfo=timezone.utc).astimezone().replace(tzinfo=None)


def search_start(site: str, day: date) -> datetime:
    """When the day's searches of this site start, in local time. The same all day long."""
    drawn = random.Random(f"{site} {day.isoformat()}").uniform(SEARCH_FROM_H, SEARCH_START_BY_H)
    return datetime.combine(day, datetime.min.time()) + timedelta(hours=drawn)


def search_hours(site: str, now: datetime) -> bool:
    """Whether a results page may be opened at this local time."""
    until = datetime.combine(now.date(), datetime.min.time()) + timedelta(hours=SEARCH_UNTIL_H)
    return search_start(site, now.date()) <= now < until


def _same_posting(asked: str, shown: str) -> bool:
    """Whether the page that is shown is the posting that was asked for."""
    wanted, found = boards.member_posting_url(asked), boards.member_posting_url(shown)
    return wanted is not None and wanted == found


async def _arrive(context: BrowserContext, page: Page, url: str) -> Callable[[], bool]:
    """Load ``url`` in ``page``. Returns what tells, now and later, whether the page led to
    another site; that call and this one raise when the site objects."""
    kept_from: list[str] = []  # the pages that the tab asked for and did not get

    def refuse(address: str) -> bool:
        if _wall(address) or not _authorized(url, address):
            kept_from.append(address)
            return True
        return False

    def turned_away() -> bool:
        """Whether the page led somewhere else. A sign-in or check page is an objection."""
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
        return turned_away
    status = response.status if response is not None else 200
    if status in _OBJECTION_STATUS:
        raise Objection(f"HTTP {status}")
    if wall := _wall(page.url):
        raise Objection(wall)
    if status in _GONE_STATUS:
        raise Gone(f"HTTP {status}")
    if status >= 400:
        raise NoAnswer(f"HTTP {status}")
    return turned_away


def _objects(signs: dict) -> None:
    """Raise when a page without the expected content asks for a password or names a check
    in its title: that is the site's objection. Any other page is only not read."""
    if _CHALLENGE_TITLE.match(str(signs.get("title", "")).strip()):
        raise Objection("a check page")
    if signs.get("password") is True:
        raise Objection("a sign-in page")


async def _read_tab(context: BrowserContext, page: Page, url: str, site: str) -> str | None:
    """Load the posting in ``page`` and return its HTML once the description is drawn.
    None when the page is not that posting or shows no description."""
    turned_away = await _arrive(context, page, url)
    if turned_away():
        return None  # the posting leads to another site: there is nothing to read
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
            _objects(signs)
            return None
        await asyncio.sleep(_POLL_S)
    if not _same_posting(url, page.url):
        return None
    return await page.content()


async def _results_tab(context: BrowserContext, page: Page, url: str) -> str | None:
    """Load a results page in ``page`` and return its HTML once its text stays the same.
    None when it led to another page of the site or to another site."""
    turned_away = await _arrive(context, page, url)
    loop = asyncio.get_running_loop()
    end, size, since, signs = loop.time() + RESULTS_WAIT_S, -1, loop.time(), {}
    while not turned_away():
        if wall := _wall(page.url):
            raise Objection(wall)
        try:
            found = await page.evaluate(_PAGE_SIGNS)
        except PlaywrightError:
            found = None  # the page is still loading, or it moved
        if isinstance(found, dict):
            signs = found
            if found.get("size", 0) != size:
                size, since = found.get("size", 0), loop.time()
        if loop.time() >= end or size > 0 and loop.time() - since >= RESULTS_STILL_S:
            _objects(signs)
            # A search that the site answers with its home page or a notice is not read.
            return await page.content() if size > 0 and _same_search(url, page.url) else None
        await asyncio.sleep(_POLL_S)
    return None


async def _in_own_tab(
    context: BrowserContext,
    load: Callable[[Page], Coroutine[Any, Any, str | None]],
    seen: list[str] | None,
) -> str | None:
    """Run ``load`` in a tab that is closed afterwards. ``seen``: see :func:`read_page`."""
    try:
        async with asyncio.timeout(READ_TIMEOUT_S), quiet.own_tab(context) as page:
            try:
                return await load(page)
            except Objection as objection:
                if seen is not None:
                    seen.append(objection.note)
                raise
    except (TimeoutError, PlaywrightError) as exc:
        raise NoAnswer(type(exc).__name__) from None


async def read_results(
    context: BrowserContext, url: str, seen: list[str] | None = None
) -> str | None:
    """The HTML of a results page, opened in a tab of its own. Raises like
    :func:`read_page`."""
    return await _in_own_tab(context, lambda page: _results_tab(context, page, url), seen)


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
    html = await _in_own_tab(context, lambda page: _read_tab(context, page, url, site), seen)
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
        return await self._state(boards.site_of(url) or "", address)

    async def search_state(self, source: str) -> str:
        """The same for a results page of this board. WAIT also outside the day's hours."""
        if not self.searches(source):
            return OFF
        if not search_hours(source, _local_now()):
            return WAIT
        return await self._state(source, f"https://www.{source}.com/")

    async def _state(self, site: str, address: str) -> str:
        await self._save_stop(site)
        held = await budget.waits(budget.signed_in_key(address))
        if held is not None:
            return AWAY if held.kind == "refused" else WAIT
        if self.away(address) is not None:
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
        address = boards.member_posting_url(url)
        if address is None:
            return Outcome("away")
        ended, posting, ticket = await self._open(
            site, address, "enrich", lambda context, seen: read_page(context, address, site, seen)
        )
        if ended is not None:
            return ended
        if posting is None or not posting.text:
            return await self._not_read(
                ticket, site, "no description", "pages without a description"
            )
        self._unreadable[site] = 0
        await budget.settle(ticket, refused=False, note="read")
        return Outcome("read", posting)

    def searches(self, source: str) -> bool:
        """Whether this board's results pages are opened in the signed-in Chrome."""
        return source in settings.CHROME_SEARCH_SITES and source in PLACE_CODES and (
            self.allowed(f"https://www.{source}.com/")
        )

    async def search(self, url: str, source: str) -> Outcome:
        """Open one results page (:func:`results_url`) under the same rules, pace and daily
        number as a posting. The caller reads the jobs from ``Outcome.page``."""
        ended, page, ticket = await self._open(
            source, url, "search", lambda context, seen: read_results(context, url, seen)
        )
        if ended is not None:
            return ended
        if not page:
            return await self._not_read(ticket, source, "not a results page", "unknown pages")
        self._unreadable[source] = 0
        await budget.settle(ticket, refused=False, note="searched")
        return Outcome("read", page=page)

    async def _not_read(self, ticket: budget.Ticket, site: str, note: str, many: str) -> Outcome:
        """A page that loaded and was not what was asked for. Two in a row stop the reader."""
        count = self._unreadable[site] = self._unreadable.get(site, 0) + 1
        if count >= UNREADABLE_IN_A_ROW:
            return await self._stopped(ticket, site, many, True)
        await budget.settle(ticket, refused=False, note=note)
        return Outcome("no_text", tried=True)

    async def _open(
        self, site: str, address: str, kind: str,
        read: Callable[[BrowserContext, list[str]], Coroutine[Any, Any, Any]],
    ) -> tuple[Outcome | None, Any, Any]:
        """Run ``read`` when the Chrome is there, signed in and free, inside the budget.
        Returns (how it ended, None, None), or (None, what was read, its budget ticket)."""
        name = SIGN_IN_SITES[site]
        seen: list[str] = []  # an objection that the read found, also when it was then cut

        def stop() -> BaseException | None:
            return _FormStarted() if quiet.busy(self.app) else None

        async with self.open_chrome() as context:
            if context is None:
                self._leave(site, AWAY_RETRY_S, "the JobPilot Chrome is not running")
                return Outcome("away"), None, None
            session = await sessions.session_state(context, name)
            await sessions.note_state(name, session)  # the owner is told once
            if session != "signed_in":
                self._leave(site, AWAY_RETRY_S, "the JobPilot Chrome is not signed in there")
                return Outcome("away"), None, None
            if await self.held_by_a_form():
                return Outcome("busy"), None, None
            ticket = await budget.reserve(address, kind, signed_in=True)
            try:
                # The read's tab is closed before this goes on.
                found = await quiet.until_stopped(
                    read(context, seen),
                    stop,
                    poll_s=quiet.BUSY_POLL_S,
                    expected=(Objection, NoAnswer, Gone),
                )
            except _FormStarted:
                if seen:  # the site objected just before the form started
                    return await self._stopped(ticket, site, seen[0]), None, None
                # The page may have been asked for: the wait between two reads holds.
                await budget.settle(ticket, refused=False, note="a form started", answered=False)
                return Outcome("cut"), None, None
            except NoAnswer:
                return await self._silence(ticket, site, "no answer", tried=False), None, None
            except Gone:
                # The site answered, about this posting only.
                await budget.settle(ticket, refused=False, note="gone")
                return Outcome("no_text", tried=True), None, None
            except Objection as exc:
                return await self._stopped(ticket, site, exc.note), None, None
            except Exception as exc:  # noqa: BLE001 - the same posting must not be reopened for ever
                logger.warning("Posting reader: %s failed: %s", site, type(exc).__name__)
                ended = await self._silence(ticket, site, "the reader failed", tried=True)
                return ended, None, None
        self._silent[site] = 0
        return None, found, ticket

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
    "read_results",
    "results_url",
    "search_hours",
    "search_start",
]
