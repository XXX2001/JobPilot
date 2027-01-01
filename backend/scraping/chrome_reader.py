# pyright: reportPrivateUsage=false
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

The reads have a request budget of their own (``backend/scraping/budget.py#signed_in_key``).
Nothing is done to pass for somebody else: no changed browser signature, no proxy, no solved
check. At the first sign that the site objects (a sign-in page, a check page, HTTP 401, 403,
429 or 999) the reader stops for a day, and says so.
"""

from __future__ import annotations

import asyncio
import logging
import random
from collections.abc import Callable, Coroutine
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any, Literal
from urllib.parse import parse_qs, urlencode, urlsplit

from playwright.async_api import BrowserContext, Page
from playwright.async_api import Error as PlaywrightError
from sqlalchemy.exc import SQLAlchemyError

from backend.browser import chrome, quiet, sessions
from backend.config import settings
from backend.database import AsyncSessionLocal
from backend.scraping import boards, budget
from backend.scraping.boards import MemberPosting
from backend.scraping.scrapling_fetcher import CHALLENGE_TITLE, SIGN_IN_PATHS
from backend.utils.time import naive_utc_now

logger = logging.getLogger(__name__)

# The boards that are read here, by their name among the owner's sign-ins (``choices.SITES``).
SIGN_IN_SITES = frozenset({"linkedin"})

READ_TIMEOUT_S = 75.0  # one read as a whole
LOAD_TIMEOUT_MS = 30_000  # for the page to answer
TEXT_WAIT_S = 20.0  # for the page to draw the description
RESULTS_WAIT_S = 30.0
RESULTS_STILL_S = 3.0  # the text of a results page has to stay the same this long
_POLL_S = 0.5
AWAY_RETRY_S = 300.0  # a Chrome that is not running or not signed in is looked at again then
# So many pages in a row that are not a posting with a description stop the reader like an
# objection: the layout changed, or the site shows a notice that this module does not know.
UNREADABLE_IN_A_ROW = 2
# So many reads in a row without any answer pause the reader: a site that stalls is not asked
# at the full pace.
SILENT_IN_A_ROW = 3
SILENT_PAUSE_S = 3600.0
# The day's searches start at a time drawn between these hours, and none starts after the
# last one. A day that was missed in the morning is searched later the same day.
SEARCH_FROM_H, SEARCH_START_BY_H, SEARCH_UNTIL_H = 8.0, 15.0, 20.0
RESULTS_AGE_DAYS = 7  # without an age limit of the owner: a daily search needs no more
# Each one was seen live: the results page showed jobs of that country only.
PLACE_CODES = {"linkedin": {"france": "105015875", "greece": "104677530"}}
_OBJECTION_STATUS = frozenset({401, 403, 429, 999})
_GONE_STATUS = frozenset({404, 410})
_CHECK_PATHS = frozenset({"checkpoint", "sorry"})
_SIGN_IN = (SIGN_IN_PATHS | {"signup"}) - _CHECK_PATHS

# Reads only: how much of the awaited text is drawn, and what else the page is. The arguments
# are the selector of the text box and of the block whose text box is not the description; a
# results page has none, and its whole text counts.
_SIGNS = """([box, apart]) => {
  const found = box
    ? [...document.querySelectorAll(box)].find((e) => !e.closest(apart))
    : document.body;
  return {
    size: !found ? 0 : (box ? found.textContent : found.innerText || '').length,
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


# ── How a read ends, when it does not end with the page ──


@dataclass(frozen=True)
class NotOpened:
    """A form has the Chrome or took it back, or there is no signed-in Chrome."""


@dataclass(frozen=True)
class Silent:
    """No answer. ``tried``: the reader itself failed, so this counts as a try of the page."""

    tried: bool


@dataclass(frozen=True)
class Unread:
    """The posting is gone, or the page does not show what was asked for."""


@dataclass(frozen=True)
class Stopped:
    """The site objected: nothing is opened there before ``until``."""

    note: str
    until: datetime
    tried: bool


Ended = NotOpened | Silent | Unread | Stopped


@dataclass(frozen=True)
class Hold:
    """Why no page of a site is opened in the Chrome now."""

    kind: Literal["stopped", "away", "pace"]
    why: str  # for the owner, in words
    until: datetime | None = None


@dataclass
class _Site:
    """What the reader remembers about one site."""

    hold: Hold | None = None
    hold_ends: float = 0.0  # on the budget's steady clock
    unreadable: int = 0  # pages in a row that were not what was asked for
    silent: int = 0  # reads in a row without an answer
    unsaved: tuple[budget.Ticket, str] | None = None  # a stop that the database does not hold yet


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
        query["start"] = str((page - 1) * boards.PAGE_SIZES[site])
    return "https://www.linkedin.com/jobs/search-results/?" + urlencode(query)


def _same_search(asked: str, shown: str) -> bool:
    """Whether the page that is shown is a results page for the words that were asked for."""
    want, got = urlsplit(asked), urlsplit(shown)
    words = parse_qs(got.query).get("keywords")
    return got.path.rstrip("/") in ("/jobs/search", "/jobs/search-results") and (
        words is None or words == parse_qs(want.query).get("keywords")
    )


def local_now() -> datetime:
    return budget._now().replace(tzinfo=UTC).astimezone().replace(tzinfo=None)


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
    if not turned_away():
        _check_answer(response.status if response is not None else 200, page.url)
    return turned_away


def _refusal(status: int, shown: str) -> str:
    """What the site objects with in its answer or by the address it shows; else ""."""
    return f"HTTP {status}" if status in _OBJECTION_STATUS else _wall(shown)


async def objection_on(page: Page, status: int = 200) -> str:
    """What the site objects with on the page that a form shows, in words; else "". A field for
    a password counts when it is visible: a job site's own form asks for none."""
    if refusal := _refusal(status, page.url):
        return refusal
    try:
        if CHALLENGE_TITLE.match((await page.title()).strip()):
            return "a check page"
        asks = page.locator('input[type="password"]').locator("visible=true")
        return "a sign-in page" if await asks.count() else ""
    except PlaywrightError:  # the page moves or is closed
        return _wall(page.url)


async def objections() -> dict[str, budget.BudgetWait]:
    """The sites that objected to a page in the owner's session less than a day ago. Neither
    the reader nor a form opens them before that time."""
    return {site: stop for site in sorted(SIGN_IN_SITES)
            if (stop := await budget.objection(f"{site}.com")) is not None}


def _check_answer(status: int, shown: str) -> None:
    if refusal := _refusal(status, shown):
        raise Objection(refusal)
    if status in _GONE_STATUS:
        raise Gone(f"HTTP {status}")
    if status >= 400:
        raise NoAnswer(f"HTTP {status}")


def _objects(signs: dict[str, Any]) -> None:
    """Raise when a page without the expected content asks for a password or names a check
    in its title: that is the site's objection. Any other page is only not read."""
    if CHALLENGE_TITLE.match(str(signs.get("title", "")).strip()):
        raise Objection("a check page")
    if signs.get("password") is True:
        raise Objection("a sign-in page")


@dataclass(frozen=True)
class _Want:
    """What one kind of page has to show before it is read."""

    box: list[str] | None  # the text box of the description; None waits for the whole page
    wait_s: float
    still_s: float  # the text stays the same this long
    is_it: Callable[[str, str], bool]  # (address asked for, address shown)


async def _read_tab(context: BrowserContext, page: Page, url: str, want: _Want) -> str | None:
    """Load ``url`` in ``page`` and return its HTML once its text is drawn and no longer grows.
    None when the page is not the one that was asked for, or stays without that text."""
    turned_away = await _arrive(context, page, url)
    clock = asyncio.get_running_loop().time
    end, size, since, signs = clock() + want.wait_s, 0, clock(), dict[str, Any]()
    while not turned_away():
        if wall := _wall(page.url):  # the page itself can lead there after loading
            raise Objection(wall)
        try:
            signs = await page.evaluate(_SIGNS, want.box or [None, None])
        except PlaywrightError:
            signs = {**signs, "size": 0}  # the page is still loading, or it moved
        if signs["size"] != size:
            size, since = signs["size"], clock()
        if clock() >= end or (size and clock() - since >= want.still_s):
            if want.box is None or not size:
                _objects(signs)
            return await page.content() if size and want.is_it(url, page.url) else None
        await asyncio.sleep(_POLL_S)
    return None


async def _in_own_tab(
    context: BrowserContext, url: str, want: _Want, seen: list[str] | None
) -> str | None:
    try:
        async with asyncio.timeout(READ_TIMEOUT_S), quiet.own_tab(context) as page:
            try:
                return await _read_tab(context, page, url, want)
            except Objection as objection:
                if seen is not None:
                    seen.append(objection.note)
                raise
    except (TimeoutError, PlaywrightError) as exc:
        raise NoAnswer(type(exc).__name__) from None


async def read_results(
    context: BrowserContext, url: str, seen: list[str] | None = None
) -> str | None:
    """The HTML of a results page, opened in a tab of its own. Raises like :func:`read_page`."""
    want = _Want(None, RESULTS_WAIT_S, RESULTS_STILL_S, _same_search)
    return await _in_own_tab(context, url, want, seen)


async def read_page(
    context: BrowserContext, url: str, seen: list[str] | None = None
) -> MemberPosting | None:
    """Open ``url`` in a tab of its own, read the posting and close the tab.

    None when the page is not that posting or shows no description. Raises :class:`Objection`
    when the site objects, :class:`Gone` when the posting does not exist and :class:`NoAnswer`
    when the page did not load. ``seen`` receives the note of an objection as soon as it is
    found, before the tab is closed: a caller that ends the read at that moment still learns
    of it.
    """
    want = _Want(list(boards.MEMBER_TEXT_BOX_CSS), TEXT_WAIT_S, _POLL_S, _same_posting)
    html = await _in_own_tab(context, url, want, seen)
    posting = boards.read_member_posting(html) if html is not None else None
    return posting if posting is not None and posting.text else None


class ChromePostings:
    """Pages read in the signed-in JobPilot Chrome, inside a budget of their own.

    ``app`` is the running application: it says whether a form has the Chrome.
    """

    def __init__(
        self,
        app: Any,  # noqa: ANN401 - FastAPI's state is untyped
        open_chrome: Callable[
            [], AbstractAsyncContextManager[BrowserContext | None]
        ] = quiet.running_chrome,
    ) -> None:
        self.app = app
        self.open_chrome = open_chrome
        self._sites = {site: _Site() for site in SIGN_IN_SITES}

    def allowed(self, url: str) -> bool:
        """Whether this site's postings are read with the owner's sign-in, never without it."""
        site = boards.site_of(url)
        return site in SIGN_IN_SITES and settings.CHROME_READ_DAILY > 0 and (
            chrome.signed_in_site_enabled(site)
        )

    def searches(self, site: str) -> bool:
        """Whether this board's results pages are opened in the signed-in Chrome."""
        return site in settings.CHROME_SEARCH_SITES and site in PLACE_CODES and (
            self.allowed(f"https://www.{site}.com/")
        )

    async def _form_has_it(self) -> bool:
        """Whether a form is being filled or was just left to the owner."""
        if quiet.busy(self.app):
            return True
        async with AsyncSessionLocal() as db:
            return await quiet.handed_over(db, naive_utc_now())

    async def hold(self, url: str) -> Hold | None:
        """Why no page of this allowed site can be opened now, or None when one can.
        Opens nothing."""
        site = self._sites[boards.site_of(url) or ""]
        await self._save_stop(site)
        wait = await budget.waits(budget.signed_in_key(url))
        if wait is not None and wait.kind == "refused":
            return Hold("stopped", f"showed {wait.note}", wait.until)
        if site.hold is not None and site.hold_ends > budget._monotonic():
            return site.hold
        if await self._form_has_it():
            return Hold("away", "a form has the JobPilot Chrome")
        if wait is not None:
            daily = f"the day's {settings.CHROME_READ_DAILY} are used"
            return Hold("pace", daily if wait.kind == "daily" else "", wait.until)
        if await asyncio.to_thread(chrome.running_endpoint) is None:
            return self._leave(site, AWAY_RETRY_S, "the JobPilot Chrome is not running")
        return None

    @staticmethod
    def _leave(site: _Site, seconds: float, why: str, until: datetime | None = None) -> Hold:
        site.hold = Hold("stopped" if until else "away", why, until)
        site.hold_ends = budget._monotonic() + seconds
        return site.hold

    async def read(self, url: str) -> MemberPosting | Ended:
        """Read one posting page. The posting is opened on the board's main host, by its
        number: that is where the owner's session is. Raises ``budget.BudgetWait`` when the
        budget of the signed-in reads allows none now."""
        site, address = boards.site_of(url) or "", boards.member_posting_url(url)
        if address is None:
            return NotOpened()
        return await self._visit(
            site, address, "enrich", lambda context, seen: read_page(context, address, seen))

    async def search(self, url: str, site: str) -> str | Ended:
        """Open one results page (:func:`results_url`) under the same rules, pace and daily
        number as a posting, and return its HTML."""
        return await self._visit(
            site, url, "search", lambda context, seen: read_results(context, url, seen))

    async def _visit[T](
        self, name: str, address: str, kind: budget.Kind,
        read: Callable[[BrowserContext, list[str]], Coroutine[Any, Any, T | None]],
    ) -> T | Ended:
        """Run ``read`` when the Chrome is there, signed in and free, inside the budget. The
        grant is taken only then, so a Chrome that is closed uses none of the day's reads."""
        site = self._sites[name]
        seen: list[str] = []  # an objection that the read found, also when it was then cut

        def stop() -> BaseException | None:
            return _FormStarted() if quiet.busy(self.app) else None

        async with self.open_chrome() as context:
            if not await self._ready(context, name):
                return NotOpened()
            assert context is not None
            ticket = await budget.reserve(address, kind, signed_in=True)
            try:
                # The read's tab is closed before this goes on.
                content = await quiet.until_stopped(
                    read(context, seen), stop, poll_s=quiet.BUSY_POLL_S,
                    expected=(Objection, NoAnswer, Gone))
            except _FormStarted:
                if seen:  # the site objected just before the form started
                    return await self._stop(site, ticket, seen[0])
                # The page may have been asked for: the wait between two reads holds.
                await budget.settle(ticket, refused=False, note="a form started", answered=False)
                return NotOpened()
            except Objection as exc:
                return await self._stop(site, ticket, exc.note)
            except Gone:  # an answer about this posting only
                await budget.settle(ticket, refused=False, note="gone")
                return Unread()
            except Exception as exc:  # noqa: BLE001 - the same posting must not be reopened for ever
                failed = not isinstance(exc, NoAnswer)
                if failed:
                    logger.warning("Posting reader: %s failed: %s", name, type(exc).__name__)
                return await self._silence(site, ticket, failed=failed)
        site.silent = 0
        if content is None:
            return await self._unreadable(site, ticket, kind)
        site.unreadable = 0
        await budget.settle(ticket, refused=False, note="read")
        return content

    async def _ready(self, context: BrowserContext | None, name: str) -> bool:
        """Whether this Chrome runs, is signed in to the site, and no form needs it."""
        if context is None:
            self._leave(self._sites[name], AWAY_RETRY_S, "the JobPilot Chrome is not running")
            return False
        session = await sessions.session_state(context, name)
        await sessions.note_state(name, session)  # the owner is told once
        if session != "signed_in":
            self._leave(self._sites[name], AWAY_RETRY_S,
                        "the JobPilot Chrome is not signed in there")
            return False
        return not await self._form_has_it()

    async def _unreadable(
        self, site: _Site, ticket: budget.Ticket, kind: budget.Kind
    ) -> Unread | Stopped:
        """A page that is not the one asked for. Several in a row count as an objection."""
        site.unreadable += 1
        if site.unreadable >= UNREADABLE_IN_A_ROW:
            return await self._stop(site, ticket, budget.UNREADABLE[kind], tried=True)
        await budget.settle(ticket, refused=False, note="not the page that was asked for")
        return Unread()

    async def _silence(self, site: _Site, ticket: budget.Ticket, *, failed: bool) -> Silent:
        """A read without an answer. Several in a row pause the reader."""
        site.silent += 1
        if site.silent >= SILENT_IN_A_ROW:
            site.silent = 0
            self._leave(site, SILENT_PAUSE_S, "its pages did not load in the JobPilot Chrome")
        note = "the reader failed" if failed else "no answer"
        await budget.settle(ticket, refused=False, note=note, answered=False)
        return Silent(tried=failed)

    async def _stop(
        self, site: _Site, ticket: budget.Ticket, note: str, *, tried: bool = False
    ) -> Stopped:
        """Record the objection: no signed-in read of this site for a day."""
        site.unreadable = 0
        until = budget._now() + timedelta(seconds=budget.SIGNED_IN_STOP_S)
        # In memory first, so that the stop holds if the database cannot be written now.
        self._leave(site, budget.SIGNED_IN_STOP_S, f"showed {note}", until)
        site.unsaved = ticket, note
        await self._save_stop(site)
        return Stopped(note, until, tried)

    @staticmethod
    async def _save_stop(site: _Site) -> None:
        """Write a stop to the budget row, so that it holds across a restart. A write that
        fails is tried again at the next look."""
        if site.unsaved is None:
            return
        ticket, note = site.unsaved
        if site.hold_ends > budget._monotonic():  # else the day is over
            try:
                await budget.settle(ticket, refused=True, note=note)
            except (SQLAlchemyError, OSError) as exc:
                logger.warning("Posting reader: a stop is not saved yet: %s", type(exc).__name__)
                return
        site.unsaved = None
