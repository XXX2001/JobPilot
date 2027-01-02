# pyright: reportPrivateUsage=false
"""Read a posting or a results page in the signed-in JobPilot Chrome, as the owner opens it.

Only for a site that the owner allowed JobPilot to use with their sign-in, and only while
that Chrome runs, is signed in to the site and is not busy with a form. One page per read,
in a background tab of JobPilot's own that is closed afterwards. The page is opened and
read: nothing is clicked, typed or scrolled. The tab loads the site only: a sign-in page,
a check page or a page of another site that the address leads to is refused before the
request leaves.

Results pages are searched here only for the sites in ``CHROME_SEARCH_SITES`` (none by
default), from a time of the day that differs each day. The same code opens every site: its
addresses are in ``known_sites.py``, and how its pages are read is in its map (``site_map.py``).

The reads have a request budget of their own (``backend/scraping/budget.py#signed_in_key``).
Nothing is done to pass for somebody else: no changed browser signature, no proxy, no solved
check. At the first sign that the site objects (a sign-in page, a check page, HTTP 401, 403,
429 or 999) the reader stops for a day, and says so.
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import re
from collections.abc import Callable, Coroutine
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any, Literal
from urllib.parse import parse_qs, urlsplit

from playwright.async_api import BrowserContext, Page, Response
from playwright.async_api import Error as PlaywrightError
from sqlalchemy.exc import SQLAlchemyError

from backend.browser import chrome, quiet, sessions
from backend.config import settings
from backend.database import AsyncSessionLocal
from backend.scraping import blocks, boards, budget, site_map
from backend.scraping.boards import MemberPosting
from backend.scraping.known_sites import SITES, KnownSite
from backend.utils.time import naive_utc_now

logger = logging.getLogger(__name__)

# The boards that can be read here: those with a switch among the owner's sign-ins.
SIGN_IN_SITES = {name: site.sign_in for name, site in SITES.items() if site.sign_in}
# Where the reader and the forms share one stop after an objection to a page in the owner's session.
ONE_STOP = frozenset({"linkedin"})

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
_GONE_STATUS = frozenset({404, 410})
_LONG_ID = re.compile(r"\d{7,}|[0-9a-fA-F]{12,}")  # not a postcode

# Reads only: how much of the awaited text is drawn, and what else the page is. The argument is
# the XPath of the description, as its map names it; without one the whole text counts.
_SIGNS = """(path) => {
  const found = path
    ? document.evaluate(path, document, null, 9, null).singleNodeValue
    : document.body;
  return {
    size: !found ? 0 : (path ? found.textContent : found.innerText || '').length,
    title: document.title || '',
    password: !!document.querySelector('input[type="password"]'),
  };
}"""


# Read only visible application cards. A saved job, "Mark as applied", an
# outbound click or a suggested job elsewhere on this page is not a receipt.
_APPLIED_URL = "https://www.linkedin.com/my-items/saved-jobs/?cardType=APPLIED"
_APPLIED_CARDS = r"""() => {
    const ids = new Set();
    const status = new RegExp(
        '^(?:application (?:submitted|sent|viewed)|applied on linkedin|' +
        'candidature (?:envoyée|transmise|consultée)|postulé sur linkedin)' +
        '(?: [·•] .+| [0-9]+ (?:minutes?|hours?|days?) ago)?$', 'i');
    for (const card of document.querySelectorAll('main li,main article,main [role=listitem]')) {
        if (!card.checkVisibility({opacityProperty:true,visibilityProperty:true}) ||
            !card.getClientRects().length) continue;
        const links = [...card.querySelectorAll('a[href]')]
            .filter(a => a.origin === location.origin && a.getClientRects().length)
            .map(a => a.pathname.match(/^\/jobs\/view\/(?:[^/]+-)?([0-9]+)\/?$/)?.[1])
            .filter(Boolean);
        if (new Set(links).size !== 1) continue;
        if ([...card.querySelectorAll('span,time,p,[role=status]')].some(e =>
            !e.closest('a,button,[role=button]') && e.getClientRects().length &&
            e.checkVisibility({opacityProperty:true,visibilityProperty:true}) &&
            status.test(e.innerText.trim()))) ids.add(links[0]);
    }
    return JSON.stringify([...ids]);
}"""


class Objection(RuntimeError):
    """The site objects to the read. ``note`` says what it showed, without any page text;
    ``retry_after``: the seconds that it asked for, where it did."""

    def __init__(self, note: str, retry_after: float | None = None) -> None:
        super().__init__(note)
        self.note, self.retry_after = note, retry_after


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
    """The posting is gone, or the page does not show what was asked for. ``page``: what came
    instead, when it stands at the right address and only its layout is unknown."""

    page: str = ""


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


def _same_search(asked: str, shown: str) -> bool:
    """Whether the page that is shown is a results page for the words that were asked for: at
    one of the two search addresses of the site, and with the same words where it names them."""
    site = SITES[boards.site_of(asked) or ""]
    paths = {blocks.path_of(search.template)
             for search in (site.signed_out, site.signed_in) if search}
    want, got = urlsplit(asked), urlsplit(shown)
    words = parse_qs(want.query)
    return blocks.path_of(shown) in paths | {blocks.path_of(asked)} and all(
        values == words[name] for name, values in parse_qs(got.query).items()
        if name in words and name in _words_of(site))


def _words_of(site: KnownSite) -> set[str]:
    """The names of the address parts that hold the keyword."""
    return {name for search in (site.signed_out, site.signed_in) if search
            for name, values in parse_qs(urlsplit(search.template).query).items()
            if "{keyword}" in values[0]}


def local_now() -> datetime:
    return budget._now().replace(tzinfo=UTC).astimezone().replace(tzinfo=None)


def search_start(site: str, day: date) -> datetime:
    """When the day's searches of this site start, in local time. The same all day long."""
    drawn = random.Random(f"{site} {day.isoformat()}").uniform(SEARCH_FROM_H, SEARCH_START_BY_H)
    return datetime.combine(day, datetime.min.time()) + timedelta(hours=drawn)


def _last_search(day: date) -> datetime:
    return datetime.combine(day, datetime.min.time()) + timedelta(hours=SEARCH_UNTIL_H)


def search_end(asked: datetime) -> datetime:
    """When the first search hours after this local time end."""
    end = _last_search(asked.date())
    return end if asked < end else _last_search(asked.date() + timedelta(days=1))


def search_hours(site: str, now: datetime) -> bool:
    """Whether a results page may be opened at this local time."""
    return search_start(site, now.date()) <= now < _last_search(now.date())


def _same_posting(asked: str, shown: str) -> bool:
    """Whether the page that is shown is the posting that was asked for: by the long number in
    its path, else in its query, else by the path itself."""
    want, got = urlsplit(asked), urlsplit(shown)
    for part in ("path", "query"):
        if numbers := set(_LONG_ID.findall(getattr(want, part))):
            return numbers <= set(_LONG_ID.findall(getattr(got, part)))
    return blocks.path_of(asked) == blocks.path_of(shown)


async def _arrive(
    context: BrowserContext, page: Page, url: str,
    stays: Callable[[str, str], bool] = _authorized,
) -> Callable[[], str]:
    """Load ``url`` in ``page``, and no page that is not where ``stays(url, page)``. Returns what
    tells, now and later, where the page led instead, or ""; that call and this one raise when the
    site objects."""
    kept_from: list[str] = []  # the pages that the tab asked for and did not get

    def refuse(address: str) -> bool:
        if blocks.at(address) or not stays(url, address):
            kept_from.append(address)
            return True
        return False

    def turned_away() -> str:
        """Where else the page led, or "". A sign-in or check page is an objection."""
        for address in kept_from:
            if wall := blocks.at(address):
                raise Objection(wall)
        return kept_from[0] if kept_from else ""

    await quiet.guard_documents(context, page, refuse)
    try:
        response = await page.goto(url, wait_until="domcontentloaded", timeout=LOAD_TIMEOUT_MS)
    except PlaywrightError:
        if not kept_from:
            raise
        response = None  # the page that it led to was refused
    if not turned_away():
        _check_answer(response, page.url)
    return turned_away


async def objection_on(page: Page, status: int = 200) -> str:
    """What the site objects with on the page that a form shows, in words; else "". A field for
    a password counts when it is visible: a job site's own form asks for none."""
    try:
        if block := blocks.of(page.url, await page.title(), status):
            return block
        asks = page.locator('input[type="password"]').locator("visible=true")
        return blocks.SIGN_IN_PAGE if await asks.count() else ""
    except PlaywrightError:  # the page moves or is closed
        return blocks.of(page.url, status=status)


async def objections() -> dict[str, budget.BudgetWait]:
    """The sites that objected to a page in the owner's session less than a day ago. Neither
    the reader nor a form opens them before that time."""
    return {site: stop for site in sorted(ONE_STOP)
            if (stop := await budget.objection(f"{site}.com")) is not None}


def _check_answer(response: Response | None, shown: str) -> None:
    status = response.status if response is not None else 200
    if block := blocks.of(shown, status=status):
        raise Objection(
            block, budget.retry_after_seconds(response.headers) if response is not None else None)
    if status in _GONE_STATUS:
        raise Gone(f"HTTP {status}")
    if status >= 400:
        raise NoAnswer(f"HTTP {status}")


def _objects(shown: str, signs: dict[str, Any]) -> None:
    """Raise when a page without the expected content asks for a password or names a check
    in its title: that is the site's objection. Any other page is only not read."""
    if block := blocks.of(shown, str(signs.get("title", ""))):
        raise Objection(block)
    if signs.get("password") is True:
        raise Objection(blocks.SIGN_IN_PAGE)


@dataclass(frozen=True)
class _Want:
    """What one kind of page has to show before it is read."""

    path: str | None  # the XPath of the description; None waits for the whole page
    wait_s: float
    still_s: float  # the text stays the same this long
    is_it: Callable[[str, str], bool]  # (address asked for, address shown)
    extract: str = ""


async def _read_tab(context: BrowserContext, page: Page, url: str, want: _Want) -> str | None:
    """Load ``url`` in ``page`` and return its HTML once its text is drawn and no longer grows,
    or when the wait is over. None when the page is not the one that was asked for."""
    turned_away = await _arrive(context, page, url)
    clock = asyncio.get_running_loop().time
    end, size, since, signs = clock() + want.wait_s, 0, clock(), dict[str, Any]()
    while not turned_away():
        if wall := blocks.at(page.url):  # the page itself can lead there after loading
            raise Objection(wall)
        try:
            signs = await page.evaluate(_SIGNS, want.path)
        except PlaywrightError:
            signs = {**signs, "size": 0}  # the page is still loading, or it moved
        if signs["size"] != size:
            size, since = signs["size"], clock()
        if clock() >= end or (size and clock() - since >= want.still_s):
            if want.path is None or not size:
                _objects(page.url, signs)
            there = want.is_it(url, page.url) and (size or want.path)
            if there and want.extract:
                return str(await page.evaluate(want.extract))
            return await page.content() if there else None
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
    context: BrowserContext, url: str, seen: list[str] | None = None, path: str | None = None
) -> str | None:
    """The HTML of a posting page, opened in a tab of its own that is closed afterwards.
    ``path``: the XPath of the description, where the site has a map.

    None when the page is not that posting. Raises :class:`Objection` when the site objects,
    :class:`Gone` when the posting does not exist and :class:`NoAnswer` when the page did not
    load. ``seen`` receives the note of an objection as soon as it is found, before the tab is
    closed: a caller that ends the read at that moment still learns of it.
    """
    want = _Want(path, TEXT_WAIT_S, _POLL_S if path else RESULTS_STILL_S, _same_posting)
    return await _in_own_tab(context, url, want, seen)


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
        """Whether this site's postings are read with the owner's sign-in, never without it.

        The sign-in of a board other than LinkedIn was switched on for its forms: its pages are
        read only where the owner also named it in ``CHROME_SEARCH_SITES``.
        """
        site = boards.site_of(url)
        return settings.CHROME_READ_DAILY > 0 and site in SIGN_IN_SITES and (
            site == "linkedin" or site in settings.CHROME_SEARCH_SITES
        ) and chrome.signed_in_site_enabled(SIGN_IN_SITES[site])

    def searches(self, site: str) -> bool:
        """Whether this board's results pages are opened in the signed-in Chrome."""
        return site in settings.CHROME_SEARCH_SITES and self.allowed(
            f"https://{SITES[site].domain}/")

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

    async def read(self, url: str, title: str = "") -> MemberPosting | Ended:
        """Read one posting page. Raises ``budget.BudgetWait`` when the budget of the signed-in
        reads allows none now.

        A page in a layout that no map reads counts at once as one that is no posting. Only when
        the model then wrote a map that reads it is the count taken back: so two notices in a
        row stop the site, whatever their language. ``title``: of the card, which the page of a
        new map has to show.
        """
        site, address = boards.site_of(url) or "", boards.posting_address(url)
        if address is None:
            return NotOpened()
        path = next((m.text for m in site_map.posting_maps(address, site)), None)

        async def posting(page: str) -> MemberPosting | None:
            text = await site_map.read_posting(page, address, site)
            how = boards.linkedin_apply_method(page) if site == "linkedin" else ""
            return MemberPosting(text, how) if text else None

        answer = await self._visit(
            site, address, "enrich",
            lambda context, seen: read_page(context, address, seen, path), posting)
        if not isinstance(answer, Unread) or not answer.page:
            return answer
        match await site_map.learn_posting(answer.page, address, title):
            case site_map.Wall():
                return await self.objected(address, "enrich")
            case site_map.Nothing(why=why):
                logger.warning("Posting reader: %s: %s", site, why)
                return answer
            case str():
                self._sites[site].unreadable = 0
                return await posting(answer.page) or answer

    async def applied_jobs(self) -> set[str] | None:
        """A single read under the posting reader's opt-in, budget and stop rules."""
        url = _APPLIED_URL
        if not self.allowed(url) or await self.hold(url):
            return None

        def same_list(asked: str, shown: str) -> bool:
            return (_authorized(asked, shown) and urlsplit(shown).path == urlsplit(asked).path
                    and parse_qs(urlsplit(shown).query).get("cardType") == ["APPLIED"])

        async def take(raw: str) -> set[str]:
            return set(json.loads(raw))

        want = _Want(None, RESULTS_WAIT_S, RESULTS_STILL_S, same_list, _APPLIED_CARDS)
        result = await self._visit(
            "linkedin", url, "enrich",
            lambda context, seen: _in_own_tab(context, url, want, seen), take)
        return result if isinstance(result, set) else set()

    async def search(self, url: str, site: str) -> str | Ended:
        """Open one results page under the same rules, pace and daily number as a posting, and
        return its HTML."""
        async def whole(page: str) -> str:
            return page

        return await self._visit(
            site, url, "search", lambda context, seen: read_results(context, url, seen), whole)

    async def objected(self, url: str, kind: budget.Kind) -> Stopped:
        """The page that was just read turned out to be a notice of the site: stop it."""
        ticket = budget.Ticket(budget.signed_in_key(url), 0.0, kind)
        return await self._stop(self._sites[boards.site_of(url) or ""], ticket, "a notice")

    async def _visit[T](
        self, name: str, address: str, kind: budget.Kind,
        read: Callable[[BrowserContext, list[str]], Coroutine[Any, Any, str | None]],
        take: Callable[[str], Coroutine[Any, Any, T | None]],
    ) -> T | Ended:
        """Open a page with ``read`` when the Chrome is there, signed in and free, inside the
        budget, and ``take`` its content. The grant is taken only then, so a Chrome that is
        closed uses none of the day's reads."""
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
                page = await quiet.until_stopped(
                    read(context, seen), stop, poll_s=quiet.BUSY_POLL_S,
                    expected=(Objection, NoAnswer, Gone))
                content = await take(page) if page else None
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
            return await self._unreadable(site, ticket, kind, page or "")
        site.unreadable = 0
        await budget.settle(ticket, refused=False, note="read")
        return content

    async def _ready(self, context: BrowserContext | None, name: str) -> bool:
        """Whether this Chrome runs, is signed in to the site, and no form needs it."""
        if context is None:
            self._leave(self._sites[name], AWAY_RETRY_S, "the JobPilot Chrome is not running")
            return False
        session = await sessions.session_state(context, SIGN_IN_SITES[name])
        await sessions.note_state(SIGN_IN_SITES[name], session)  # the owner is told once
        # Of some sites no cookie is known. The owner named such a site in CHROME_SEARCH_SITES,
        # which says that they signed in; a sign-in page is then an objection, as elsewhere.
        if session == "signed_out":
            self._leave(self._sites[name], AWAY_RETRY_S,
                        "the JobPilot Chrome is not signed in there")
            return False
        return not await self._form_has_it()

    async def _unreadable(
        self, site: _Site, ticket: budget.Ticket, kind: budget.Kind, page: str
    ) -> Unread | Stopped:
        """A page that is not the one asked for. Several in a row count as an objection."""
        site.unreadable += 1
        if site.unreadable >= UNREADABLE_IN_A_ROW:
            return await self._stop(site, ticket, budget.UNREADABLE[kind], tried=True)
        await budget.settle(ticket, refused=False, note="not the page that was asked for")
        return Unread(page)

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
