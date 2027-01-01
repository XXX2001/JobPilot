"""The paced search of the job boards.

The searches (keyword x place x page, per board and per site that the owner added and JobPilot
learnt, ``ways.py``) are a queue in the table ``search_plan``.
A scheduler tick sends at most one request per site, and only when the site's request budget
(``backend/scraping/budget.py``) allows one: either the search that has waited longest, or
the posting page of the best-ranked match that has no description yet
(``backend/scraping/readings.py``). Both kinds share the budget and take turns. What was
fetched and when is kept, so a restart or a refusal loses nothing and every keyword and every
place gets its turn.

Where the owner allowed it, a search runs in the signed-in JobPilot Chrome instead
(``backend/scraping/chrome_reader.py``), inside a budget of its own.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Coroutine
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any, assert_never
from urllib.parse import unquote

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.ws import broadcast_status
from backend.api.ws_models import Status
from backend.applier import autopilot
from backend.config import settings
from backend.database import AsyncSessionLocal
from backend.matching.matcher import load_matcher
from backend.matching.prefs import SearchPrefs, load_prefs
from backend.models.job import HostBudget, JobSource, SearchPlanItem
from backend.models.schemas import RawJob
from backend.monitor.store import ALERT_PENDING, ingest, raw_to_details, write_lock
from backend.scraping import (
    boards,
    budget,
    chrome_reader,
    feeds,
    first_visit,
    jobs_left,
    places,
    plain_browser,
    plan_status,
    site_map,
    ways,
)
from backend.scraping.boards import is_paced
from backend.scraping.chrome_reader import ChromePostings, NotOpened, Silent, Stopped, Unread
from backend.scraping.custom_sites import recent
from backend.scraping.empty_page import says_empty
from backend.scraping.known_sites import SITES, Query
from backend.scraping.plan_status import PlanStatus
from backend.scraping.readings import Reading, Readings
from backend.scraping.scrapling_fetcher import ScraplingFetcher, SiteBlocked
from backend.scraping.site_prompts import SITE_CONFIGS, display_name
from backend.scraping.source_health import SourceHealthTracker
from backend.scraping.ways import Asks, Feed, Learnt, NotLearnt, Pages, Visit, Way
from backend.utils.time import naive_utc_now

logger = logging.getLogger(__name__)

MAX_PAGES = 5  # cap on a source's ``config.max_pages``
MAX_ITEM_FAILS = 3  # then a search that keeps failing waits for the next cycle
MAX_ERROR_CHARS = 300

Group = tuple[int, bool]  # (board, in the signed-in Chrome or not): started again together


@dataclass(frozen=True)
class Search:
    """One search of the plan, and how it is made today."""

    item: SearchPlanItem
    source: JobSource
    url: str
    in_chrome: bool
    way: Way | None = None  # of a site that the owner added; None: a job board

    @property
    def name(self) -> str:
        """Its name for the owner."""
        return display_name(self.source.name) if self.way is None else ways.name_of(self.source)

    @property
    def site(self) -> str:
        return budget.site_key(self.url)

    @property
    def left_over(self) -> bool:
        """Whether it still waits after the day of its round: in the signed-in Chrome, after the
        first search hours that followed the request; signed out, after 24 hours."""
        asked, now = self.item.requested_at, naive_utc_now()
        if not self.item.pending or asked is None:
            return False
        if self.in_chrome:
            return _local(now) >= chrome_reader.search_end(_local(asked))
        return now - asked >= timedelta(days=1)

    @property
    def group(self) -> Group:
        return self.source.id, self.in_chrome

    @property
    def words(self) -> str:
        where = f" in {self.item.location}" if self.item.location else ""
        chrome = " in the JobPilot Chrome" if self.in_chrome else ""
        what = f", “{self.item.keyword}”" if self.item.keyword else ""
        return f"{self.name}{chrome}{what}{where}"


# ── How a search ends ──


@dataclass(frozen=True)
class Found:
    """The page was read and its jobs are stored."""

    jobs: int
    new: int
    deeper: bool = False  # the next page is worth a request


@dataclass(frozen=True)
class Refused:
    """The site refused. The search keeps its place, behind the others."""

    why: str


@dataclass(frozen=True)
class Failed:
    """No page, or one that a second look may read: tried again, ``MAX_ITEM_FAILS`` times."""

    why: str


@dataclass(frozen=True)
class NotRead:
    """A page came and nobody could read it: asking again would not help in this cycle.
    Never the same as a search without a result."""

    why: str


Missed = Refused | Failed | NotRead


def _local(when: datetime) -> datetime:
    """A stored UTC time on the owner's clock."""
    return when.replace(tzinfo=UTC).astimezone().replace(tzinfo=None)


def _local_day(when: datetime) -> date:
    """The owner's calendar day of a stored UTC time."""
    return _local(when).date()


def _country(source: JobSource, place: str) -> str:
    """Where the jobs of this search are, when the place or else the source says it."""
    code = str((source.config or {}).get("country") or "").strip().lower()
    return places.country_of(place) or (code if len(code) == 2 and code.isalpha() else "")


def _first_query(start: str, prefs: SearchPrefs) -> Query | None:
    """The search that a first visit makes: the one of the owner that its address holds, the
    longest words first. Else the first with a word that the address does not hold, so that the
    address after a search shows where its words stand."""
    queries = [Query(word, place) for word in prefs.keywords for place in prefs.places]

    def rank(query: Query) -> tuple[bool, bool, int, bool]:
        address = ways.template(start, query)
        held = ways.KEYWORD in address
        return (held, held and ways.PLACE in address, len(query.keyword) if held else 0,
                query.keyword.casefold() not in unquote(start).casefold())

    return max(queries, key=rank, default=None)


def _is_planned(source: JobSource) -> bool:
    return is_paced(source) or ways.way_of(source) is not None


def _wanted(source: JobSource, prefs: SearchPrefs) -> list[tuple[int, str, str]]:
    """The searches of one source: one for each address that the settings make different."""
    address = way.address if (way := ways.way_of(source)) else ways.KEYWORD + ways.PLACE
    return [
        (source.id, keyword if ways.KEYWORD in address else "",
         place if ways.PLACE in address else "")
        for keyword in prefs.keywords for place in prefs.places]


def _turn(
    reading: Reading | None, search: Search | None, row: HostBudget | None
) -> Search | Reading | None:
    """Whether a site is asked for a posting or for a search now: in turns. But a site that
    refused the last posting page gets its searches first."""
    after_search = row is not None and row.last_kind == "search" and row.block_kind != "enrich"
    return reading if reading is not None and (search is None or after_search) else search


def _goes_on(search: Search, off_since: datetime | None) -> bool:
    """Whether this search waits in a round that still goes on."""
    asked = search.item.requested_at
    return search.item.pending and not search.left_over and (
        off_since is None or (asked is not None and asked > off_since))


def _on_added_site(turn: Search | Reading) -> bool:
    """Whether this is a site that the owner added, not a job board."""
    if isinstance(turn, Search):
        return turn.way is not None
    return boards.site_of(turn.url) is None


class PacedSearch:
    """Owns the plan: tops it up, spends the budget tick by tick, and says where it stands."""

    def __init__(
        self, fetcher: ScraplingFetcher, health: SourceHealthTracker, chrome: ChromePostings
    ) -> None:
        self.fetcher = fetcher
        self.health = health
        self.chrome = chrome
        self.readings = Readings(fetcher, chrome)
        self.last_status: Status | None = None
        self._running = False
        self._added: asyncio.Task[None] | None = None  # work on added sites under way
        self._visits: set[int] = set()  # first visits under way, by source
        self._unread: dict[str, int] = {}  # per host, results pages in a row that were not read

    # ── The plan ──

    def _search(self, item: SearchPlanItem, source: JobSource, max_age: int | None) -> Search:
        """In the signed-in Chrome where the board is searched there and knows the place; else
        signed out."""
        if way := ways.way_of(source):
            url = way.at(Query(item.keyword, item.location))
            return Search(item, source, url, in_chrome=False, way=way)
        site = SITES[source.name]
        country = _country(source, item.location) or SITE_CONFIGS[source.name]["country_codes"][0]
        query = Query(item.keyword, item.location, country, max_age, item.page)
        if self.chrome.searches(source.name):
            url = (site.signed_in or site.signed_out).address(query)
            if url:
                return Search(item, source, url, in_chrome=True)
        return Search(item, source, site.signed_out.address(query), in_chrome=False)

    async def searches(self) -> list[Search]:
        """Every search of the enabled boards, in the order in which they are made: first pages
        before further pages, then the one that was fetched longest ago, never first."""
        async with AsyncSessionLocal() as db:
            max_age = (await load_prefs(db)).max_age_days
            rows = await db.execute(
                select(SearchPlanItem, JobSource)
                .join(JobSource, JobSource.id == SearchPlanItem.source_id)
                .where(JobSource.enabled)
                .order_by(
                    SearchPlanItem.page, SearchPlanItem.last_fetched_at.is_not(None),
                    SearchPlanItem.last_fetched_at, SearchPlanItem.id))
            return [self._search(item, source, max_age)
                    for item, source in rows if _is_planned(source)]

    async def top_up(self, only: set[Group] | None = None) -> PlanStatus:
        """Start the plan, or add what is missing to a plan that is under way.

        Every keyword x place of the search settings gets a search on each enabled board.
        Searches that are no longer wanted are removed. While searches of a group still wait,
        its finished ones are not asked for again: a second request during a cycle adds no
        request to a site. What an earlier round left over starts again with the others. Sends
        nothing itself. *only*: the groups that start again; None is all of them.
        """
        if not settings.SCRAPLING_ENABLED:
            return await self.status()
        now = naive_utc_now()
        # One at a time: two refreshes at once must not both insert the same search.
        async with write_lock(), AsyncSessionLocal() as db:
            prefs = await load_prefs(db)
            sources = {s.id: s for s in await db.scalars(
                select(JobSource).where(JobSource.enabled)) if _is_planned(s)}
            wanted = dict.fromkeys(
                key for source in sources.values() for key in _wanted(source, prefs))
            off_since = (await autopilot.load(db)).stopped_since
            first_pages: dict[tuple[int, str, str], SearchPlanItem] = {}
            under_way: set[Group] = set()
            for item in await db.scalars(select(SearchPlanItem)):
                key = item.source_id, item.keyword, item.location
                if key not in wanted:
                    await db.delete(item)
                    continue
                if item.page == 1:
                    first_pages[key] = item
                search = self._search(item, sources[key[0]], None)
                if search.left_over and item.page > 1 and (only is None or search.group in only):
                    item.pending = False  # the new first page decides about it
                elif _goes_on(search, off_since):
                    under_way.add(search.group)
            for key in wanted:
                item = first_pages.get(key)
                if item is None:
                    db.add(SearchPlanItem(
                        source_id=key[0], keyword=key[1], location=key[2], page=1,
                        pending=True, requested_at=now))
                    continue
                group = self._search(item, sources[key[0]], None).group
                if group not in under_way and (only is None or group in only):
                    item.pending, item.requested_at, item.fail_count = True, now, 0
            await db.commit()
        status = await self.status()
        self.last_status = Status(message=status.text, progress=status.progress)
        return status

    def _is_due(self, group: list[Search], hours: float) -> bool:
        """Whether the finished searches of a group start again.

        Signed out: *hours* after the last request, also after one that failed. In the signed-in
        Chrome: by the calendar, once a day at most, counted from the day they were asked for;
        so many hours after the last page would move them later each day.
        """
        now = naive_utc_now()
        fetched = [s.item.last_fetched_at for s in group if s.item.last_fetched_at]
        asked = [s.item.requested_at for s in group if s.item.requested_at]
        if not group[0].in_chrome:
            last = max(fetched + asked, default=None)
            return last is None or now - last >= timedelta(hours=hours)
        last = max(asked or fetched, default=None)
        return last is None or (
            (_local_day(now) - _local_day(last)).days >= max(1, round(hours / 24)))

    async def _repeat_if_due(self) -> None:
        """Start finished searches again, once the jobs already found are done. Each group by
        itself: a board that keeps refusing must not hold the others back, nor a Chrome that is
        away the signed-out searches."""
        async with AsyncSessionLocal() as db:
            hours = (await autopilot.load(db)).repeat_hours
        if hours <= 0:
            return
        groups: dict[Group, list[Search]] = {}
        for search in await self.searches():
            groups.setdefault(search.group, []).append(search)
        due = {
            key for key, group in groups.items()
            if all(not s.item.pending or s.left_over for s in group)
            and self._is_due(group, hours)
            and (not key[1] or chrome_reader.search_hours(
                group[0].source.name, chrome_reader.local_now()))
        }
        if due and await jobs_left.count(self.readings):
            return
        if due or not groups:
            logger.info("Search plan: %d boards start again after %.1f h", len(due), hours)
            await self.top_up(only=due)

    # ── One tick ──

    async def tick(self) -> None:
        """Send at most one signed-out request per site, when its budget allows one, and
        open at most one page per kind and site in the signed-in Chrome. Never raises."""
        if self._running:
            return
        self._running = True
        try:
            async with AsyncSessionLocal() as db:
                if await autopilot.asleep(db):
                    return
            await self._repeat_if_due()
            await self._one_request_per_site()
        except Exception:  # noqa: BLE001 - the scheduler must keep ticking
            logger.warning("Search plan: the tick could not finish", exc_info=True)
        finally:
            self._running = False

    async def _one_request_per_site(self) -> None:
        for site, search in (await self._waiting(in_chrome=True)).items():
            if await self._chrome_can_search(search):
                await self._guarded(site, self._run(search))
        readings = await self.readings.next(await self._kept_for_searches())
        budgets = await budget.snapshot()
        waiting = await self._waiting(in_chrome=False)  # now: a page in Chrome takes minutes
        for site in sorted(waiting.keys() | readings.keys()):
            reading, search = readings.get(site), waiting.get(site)
            if reading is not None and reading.in_chrome:
                # Its own budget: the signed-out request of this tick is a search.
                await self._guarded(site, self._read(reading))
                reading = None
            turn = _turn(reading, search, budgets.get(site))
            if turn is None or await budget.waits(site) is not None:
                continue
            if not _on_added_site(turn):
                await self._guarded(site, self._do(turn))
            elif self._added is None or self._added.done():
                # One at a time, beside the ticks: a site that is slow to answer holds up neither
                # the boards nor the JobPilot Chrome. The others have their turn at a later tick.
                self._added = asyncio.create_task(self._guarded(site, self._do(turn)))

    def _do(self, turn: Search | Reading) -> Coroutine[Any, Any, None]:
        return self._run(turn) if isinstance(turn, Search) else self._read(turn)

    async def _waiting(self, *, in_chrome: bool) -> dict[str, Search]:
        """The next search of each site. What an earlier round left over waits like a new round,
        until the jobs already found are done."""
        pending = [search for search in await self.searches()
                   if search.item.pending and search.in_chrome == in_chrome]
        left_over = [search for search in pending if search.left_over and (
            not in_chrome or chrome_reader.search_hours(
                search.source.name, chrome_reader.local_now()))]
        if left_over and await jobs_left.count(self.readings):
            pending = [search for search in pending if not search.left_over]
        elif left_over:
            await self._go_on_with(left_over)
        waiting: dict[str, Search] = {}
        for search in pending:
            waiting.setdefault(search.site, search)
        return waiting

    @staticmethod
    async def _go_on_with(left_over: list[Search]) -> None:
        """Date them now, as one round: the first job that one of them finds must not hold back
        the others. At the level Off an old request stays an old one."""
        async with write_lock(), AsyncSessionLocal() as db:
            if (await autopilot.load(db)).stage == "off":
                return
            for item in await db.scalars(select(SearchPlanItem).where(
                    SearchPlanItem.id.in_([search.item.id for search in left_over]))):
                item.requested_at = naive_utc_now()
            await db.commit()

    @staticmethod
    async def _guarded(site: str, work: Coroutine[Any, Any, None]) -> None:
        try:
            with suppress(budget.BudgetWait):  # another caller was first: nothing was sent
                await work
        except Exception:  # noqa: BLE001 - one site must not stop the others
            logger.warning("Search plan: %s failed", site, exc_info=True)

    async def _kept_for_searches(self) -> dict[str, int]:
        """Per board, the signed-in pages of today that the searches still need."""
        async with AsyncSessionLocal() as db:
            hours = (await autopilot.load(db)).repeat_hours
        left = await jobs_left.count(self.readings)
        if left:
            hours = 0  # no search starts again today before those jobs are done
        groups: dict[str, list[Search]] = {}
        for search in await self.searches():
            if search.in_chrome:
                groups.setdefault(search.source.name, []).append(search)
        return {
            board: len(group) if hours > 0 and self._is_due(group, hours)
            else sum(s.item.pending and not (left and s.left_over) for s in group)
            for board, group in groups.items()
        }

    async def _read(self, reading: Reading) -> None:
        if event := await self.readings.read(reading):
            await self._say(event)

    # ── A search ──

    async def _run(self, search: Search) -> None:
        """Make one search, store what it found and say so."""
        name = search.source.name
        try:
            answer = await self._answer(search)
        except budget.BudgetWait:
            raise
        except Exception as exc:  # it counts: else this search would hold back those behind it
            logger.exception("Search plan: %s failed", search.words)
            answer = Failed(f"the search failed ({type(exc).__name__})")
        match answer:
            case NotOpened():
                return  # it waits for the Chrome
            case Found():
                self.health.record(
                    name, outcome="ok" if answer.jobs else "empty", job_count=answer.jobs)
                event = (
                    f"{answer.jobs} job{'s' * (answer.jobs != 1)} found, "
                    f"{answer.new} new match{'es' * (answer.new != 1)}")
            case Refused(why=why) | Failed(why=why) | NotRead(why=why):
                blocked = "Blocked: " * isinstance(answer, Refused)
                self.health.record(name, outcome="error", error=blocked + why)
                event = why
            case _:
                assert_never(answer)
        await self._mark(search.item.id, answer)
        await self._say(f"{search.words}: {event}")

    async def _answer(self, search: Search) -> Found | Missed | NotOpened:
        """Ask for the results page and store its cards."""
        ask = self._open_in_chrome if search.in_chrome else self._ask_signed_out
        answer = await ask(search)
        return await self._store(search, answer) if isinstance(answer, list) else answer

    async def _ask_signed_out(self, search: Search) -> list[RawJob] | Missed:
        name = search.source.name
        try:
            match search.way:
                case None:
                    html = await self.fetcher.fetch_page(search.url, site=name)
                case Feed():
                    html = await feeds.fetch(search.url)
                case Pages():
                    html = await plain_browser.fetch_page(search.url)
        except budget.BudgetWait:
            raise
        except SiteBlocked as exc:
            return Refused(str(exc))
        except Exception as exc:  # noqa: BLE001 - no answer
            return Failed(f"the page could not be fetched ({type(exc).__name__})")
        if search.way is not None:
            return await self._read_added_site(html, search)
        try:
            jobs = await self.fetcher.read_listing(html, site=name, url=search.url)
        except Exception as exc:  # noqa: BLE001 - asking the site again would not read it
            return NotRead(f"the page could not be read ({type(exc).__name__})")
        # Without a job the page has to say so itself: to the reader of its board, or in words.
        known = boards.read_cards(name, html) is not None if name in boards.READ_IN_CODE else (
            says_empty(html))
        return jobs if jobs or known else NotRead("the page was not recognised")

    async def _read_added_site(self, text: str, search: Search) -> list[RawJob] | Missed:
        """What a site of the owner answered, read in the way that its first visit learnt."""
        if not text:
            return Failed("the page is gone")
        if isinstance(search.way, Pages):
            return await self._read_results(text, search)
        try:
            return await feeds.read(text, search.url, search.source.name, search.name)
        except Exception as exc:  # noqa: BLE001 - a feed can hold anything
            return Failed(f"the feed could not be read ({type(exc).__name__})")

    async def _chrome_can_search(self, search: Search) -> bool:
        name = search.source.name
        return (
            chrome_reader.search_hours(name, chrome_reader.local_now())
            and not self.unreadable(search)
            and await self.chrome.hold(search.url) is None
        )

    def unreadable(self, search: Search) -> bool:
        """Whether opening another results page is pointless: no map could be written a short
        while ago, and there is none, or the last two pages were not read."""
        host = site_map.host_of(search.url)
        return site_map.paused(host) and (
            not site_map.card_maps(search.url, search.source.name)
            or self._unread.get(host, 0) >= 2)

    async def _open_in_chrome(self, search: Search) -> list[RawJob] | Missed | NotOpened:
        match answer := await self.chrome.search(search.url, search.source.name):
            case NotOpened():
                return answer
            case Stopped(note=note):
                return Refused(f"the site showed {note}")
            case Silent() | Unread():
                return Failed("the results page was not shown")
            case str():
                return await self._read_results(answer, search)
            case _:
                assert_never(answer)

    async def _read_results(self, page: str, search: Search) -> list[RawJob] | Missed:
        """Code reads the page with the site's map; a model is asked only when there is no map, or
        the map no longer reads the page."""
        url, name, host = search.url, search.source.name, site_map.host_of(search.url)
        employer = search.name if search.way else ""
        mapped = bool(site_map.card_maps(url, name))
        jobs, why = await site_map.read_cards(page, url, name, employer)
        answer: list[RawJob] | site_map.Wall | site_map.Nothing = jobs
        # "No result" counts only from a page without a list, on a site whose map has worked:
        # a full page can say it about a filter, or stand in a layout that is new.
        if jobs or ((mapped or search.way) and says_empty(page) and not site_map.lists_ids(page)):
            pass
        elif mapped and not search.item.fail_count:
            answer = site_map.Nothing(why)  # it may only have been slow: opened once more first
        else:
            answer = await site_map.learn_cards(page, url, name, why, employer=employer)
        self._unread[host] = (
            self._unread.get(host, 0) + 1 if isinstance(answer, site_map.Nothing) else 0)
        match answer:
            case site_map.Wall():
                if search.way:
                    return Refused(str(await plain_browser.objected(url)))
                stopped = await self.chrome.objected(url, "search")
                return Refused(f"the site showed {stopped.note}")
            case site_map.Nothing(why=why):
                return Failed(f"the page was not read: {why}")
            case list():
                return answer

    async def _store(self, search: Search, jobs: list[RawJob]) -> Found | NotRead:
        item, source = search.item, search.source
        country = _country(source, item.location)
        if not places.stamp(jobs, country):
            return NotRead(f"the site searched another country than {item.location or country}")
        count, new = await store_cards(source.id, jobs)
        if search.way:
            return Found(count, new)
        full = count >= SITES[source.name].page_size
        pages = min(int((source.config or {}).get("max_pages") or 1), MAX_PAGES)
        return Found(count, new, deeper=full and new > 0 and item.page < pages)

    async def _mark(self, item_id: int, answer: Found | Missed) -> None:
        """Record one attempt. Every attempt moves the search behind the others."""
        async with AsyncSessionLocal() as db:
            item = await db.get(SearchPlanItem, item_id)
            if item is None:
                return
            item.last_fetched_at = naive_utc_now()
            item.last_error = None if isinstance(answer, Found) else answer.why[:MAX_ERROR_CHARS]
            match answer:
                case Found(jobs=jobs, new=new, deeper=deeper):
                    item.pending, item.fail_count = False, 0
                    item.last_found, item.last_new = jobs, new
                    if deeper:
                        await self._plan_next_page(db, item)
                case Refused():
                    pass
                case Failed():
                    item.fail_count += 1
                    item.pending = item.fail_count < MAX_ITEM_FAILS
                case NotRead():
                    item.pending = False
            await db.commit()

    @staticmethod
    async def _plan_next_page(db: AsyncSession, item: SearchPlanItem) -> None:
        key = dict(source_id=item.source_id, keyword=item.keyword, location=item.location,
                   page=item.page + 1)
        following = (await db.scalars(select(SearchPlanItem).filter_by(**key))).first()
        if following is None:
            following = SearchPlanItem(**key)
            db.add(following)
        # Part of the same request: after a switch to Off it is not a new one.
        following.pending, following.fail_count = True, 0
        following.requested_at = item.requested_at or naive_utc_now()

    # ── A site that the owner added ──

    def visiting(self, source_id: int) -> bool:
        return source_id in self._visits

    async def first_visit(self, source_id: int, *, confirmed: bool = False) -> Visit | None:
        """Visit the site now, because the owner asked for it, and keep what was learnt.
        ``confirmed``: they agreed to the other site that it leads to. A visit that fails keeps
        what an earlier one learnt. None: the site is gone, or a visit is under way.

        Raises ``budget.BudgetWait`` when the site was asked a moment ago or refuses.
        """
        if source_id in self._visits:
            return None
        self._visits.add(source_id)
        try:
            return await self._first_visit(source_id, confirmed)
        finally:
            self._visits.discard(source_id)

    async def _first_visit(self, source_id: int, confirmed: bool) -> Visit | None:
        async with AsyncSessionLocal() as db:
            source, prefs = await db.get(JobSource, source_id), await load_prefs(db)
        if source is None or not source.url:
            return None
        known = ways.visit_of(source.config)
        agreed: list[str] = (source.config or {}).get("hosts") or []
        hosts = list(dict.fromkeys([site_map.host_of(source.url), *agreed]))
        if confirmed and isinstance(known, Asks):
            hosts.append(site_map.host_of(known.address))
        query = _first_query(source.url, prefs)
        if query is None:
            return NotLearnt(why="Add a search keyword in the settings first")
        if not settings.SCRAPLING_ENABLED:
            return NotLearnt(why="The search is switched off (SCRAPLING_ENABLED)")
        visited = await first_visit.learn(source, query, hosts)
        if isinstance(visited.visit, NotLearnt) and isinstance(known, Learnt):
            return visited.visit
        async with write_lock(), AsyncSessionLocal() as db:
            row = await db.get(JobSource, source_id)
            if row is None:
                return None
            row.config = (row.config or {}) | {
                "hosts": hosts, "visit": visited.visit.model_dump(mode="json")}
            if isinstance(visited.visit, Learnt):
                await self._plan_later(db, row, prefs)
            await db.commit()
        if isinstance(visited.visit, Learnt):
            await self._keep_first_jobs(source_id, visited, query)
        return visited.visit

    @staticmethod
    async def _plan_later(db: AsyncSession, source: JobSource, prefs: SearchPrefs) -> None:
        """Put the searches of a learnt site into the plan, as finished ones: they wait for the
        next round. The owner asked for the visit only, so it neither starts them nor wakes a
        plan that is off."""
        wanted = dict.fromkeys(_wanted(source, prefs))
        for item in await db.scalars(
                select(SearchPlanItem).where(SearchPlanItem.source_id == source.id)):
            key = source.id, item.keyword, item.location
            if item.page == 1 and key in wanted:
                del wanted[key]
            else:
                await db.delete(item)
        db.add_all(SearchPlanItem(
            source_id=source.id, keyword=keyword, location=place, page=1, pending=False)
            for _, keyword, place in wanted)

    async def _keep_first_jobs(
        self, source_id: int, visited: first_visit.Visited, query: Query
    ) -> None:
        """Take the jobs of the search just made."""
        made = [s for s in await self.searches() if s.source.id == source_id
                and s.way is not None and s.url == s.way.at(query)]
        for search in made[:1]:
            answer = await self._store(search, visited.jobs)
            await self._mark(search.item.id, answer)

    # ── Status ──

    async def status(self) -> PlanStatus:
        """What was found, what is new, what waits and until when, in numbers and in words."""
        return await plan_status.status(self)

    async def _say(self, event: str) -> None:
        """Broadcast what just happened and where the plan stands; keep it for the route."""
        try:
            status = await self.status()
            # Where the plan stands comes first: a status bar shows the start of a message.
            message = f"{status.text} Last: {event}."
            self.last_status = Status(message=message, progress=status.progress)
            await broadcast_status(message, progress=status.progress)
        except Exception:  # noqa: BLE001 - a status that fails changes nothing
            logger.warning("Search plan: status not sent", exc_info=True)


async def store_cards(source_id: int, jobs: list[RawJob]) -> tuple[int, int]:
    """Store the cards of one results page and match every job that has no match yet.
    Returns (jobs inside the age limit, new matches).

    The board's own search found them, so the title gate judges them and not the score. A new
    match may alert the owner once the shortlist says "apply".
    """
    async with write_lock(), AsyncSessionLocal() as db:
        prefs, matcher = await load_prefs(db), await load_matcher(db)
        source = await db.get(JobSource, source_id)
        if source is None:
            return 0, 0  # removed meanwhile
        jobs = recent(jobs, prefs.max_age_days)
        stored = await ingest(db, source, jobs, prefs, matcher, floor=0.0, all_known=True)
        for match, job in stored.matches:
            match.criteria_hash = ALERT_PENDING
            match.triage_model = match.triage_model or "title:"
            if match.provisional:
                match.pre_score = matcher.title_rank(
                    raw_to_details(job), prefs.filters, prefs.criteria)
        source.last_scraped_at = naive_utc_now()
        await db.commit()
        return len(jobs), len(stored.matches)
