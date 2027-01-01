"""The paced search of the job boards.

The searches (keyword x place x page, per board) are a queue in the table ``search_plan``.
A scheduler tick sends at most one request per site, and only when the site's request budget
(``backend/scraping/budget.py``) allows one: either the search that has waited longest, or
the posting page of the best-ranked match that has no description yet. Both kinds share the
budget and take turns. What was fetched and when is kept, so a restart or a refusal loses
nothing and every keyword and every place gets its turn.

Where the owner allowed JobPilot to use their sign-in on a site, a posting page is read in
the signed-in JobPilot Chrome instead (``backend/scraping/chrome_reader.py``), inside a
budget of its own. The signed-out requests to that site are then search pages only.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import TYPE_CHECKING

from lxml import etree
from lxml import html as lxml_html
from sqlalchemy import and_, func, select

from backend.api.ws_models import Status
from backend.applier import autopilot
from backend.config import settings
from backend.database import AsyncSessionLocal
from backend.defaults import DAILY_LIMIT
from backend.matching.matcher import load_matcher
from backend.matching.prescore import title_fails
from backend.matching.scorer import PROVISIONAL_MIN_CHARS
from backend.models.job import HostBudget, Job, JobMatch, JobSource, SearchPlanItem
from backend.models.schemas import RawJob
from backend.models.user import SearchSettings
from backend.monitor import poller
from backend.monitor.store import (
    ALERT_PENDING,
    match_new,
    raw_to_details,
    rescore_all,
    upsert_discovered,
)
from backend.scraping import boards, budget, chrome_reader, site_map
from backend.scraping.boards import PACED_SITES, is_paced
from backend.scraping.deduplicator import is_aggregator
from backend.scraping.details import DETAIL_ADAPTERS, posting_ref
from backend.scraping.scrapling_fetcher import SiteBlocked
from backend.scraping.site_prompts import SITE_CONFIGS
from backend.security.sanitizer import sanitize_url
from backend.utils.time import naive_utc_now

if TYPE_CHECKING:
    from backend.scraping.chrome_reader import ChromePostings
    from backend.scraping.scrapling_fetcher import ScraplingFetcher
    from backend.scraping.source_health import Outcome, SourceHealthTracker

logger = logging.getLogger(__name__)

MAX_PAGES = 5  # cap on a source's ``config.max_pages``
MAX_ITEM_FAILS = 3  # then a search that keeps failing waits for the next cycle
ENRICH_TRIES = 2  # per match
ENRICH_RETRY_AFTER = timedelta(hours=6)
CANDIDATE_LIMIT = 2000
MAX_ERROR_CHARS = 300
# How the posting page of a site is read at this tick.
IN_CHROME = "chrome"  # in the signed-in JobPilot Chrome, inside its own budget
TAKING_TURNS = "turns"  # signed out, in turn with the searches (a site with no signed-in reader)


@dataclass
class PlanStatus:
    """Where the plan stands, for the status route and the status texts."""

    waiting: int = 0  # searches that wait
    total: int = 0  # searches of the plan (first pages)
    done: int = 0  # fetched and read since they were last asked for
    failed: int = 0  # given up for this cycle: no answer three times, or a page not read
    found: int = 0  # jobs on those pages
    new: int = 0  # new matches from those pages
    to_read: int = 0  # matches whose description can still be read
    read_today: int = 0  # posting pages asked for today, read or not
    next_at: datetime | None = None  # naive UTC: the earliest next request
    text: str = ""


def _local(when: datetime) -> str:
    """A stored naive-UTC time in the computer's time zone, for a status text."""
    local = when.replace(tzinfo=timezone.utc).astimezone()
    today = datetime.now().astimezone().date()
    return local.strftime("%H:%M" if local.date() == today else "%d %b %H:%M")


_EMPTY_PAGE_RE = re.compile(
    r"\baucun(?:e)?\s+(?:offre|résultat|resultat|emploi|poste|annonce)s?\b"
    r"|\bpas de\s+(?:résultat|resultat)s?\b"
    r"|\bn'avons\s+(?:pas|rien)\s+trouvé\b"
    r"|(?<![\d(])0\s+(?:offre|résultat|resultat|emploi|job|result)s?\b"
    r"|\bno\s+(?:matching\s+)?(?:jobs?|results?|openings?|positions?|vacanc(?:y|ies))\b"
    r"|\bdid not match any\b"
    r"|\bcouldn't find any\b"
    r"|δεν βρέθηκαν"
    r"|κανένα αποτέλεσμα"
)


def _says_empty(html: str) -> bool:
    """Whether the page itself says there is no result, in French, English or Greek."""
    if not html.strip():
        return False
    try:
        tree = lxml_html.fromstring(
            html.encode("utf-8", "replace"),
            parser=lxml_html.HTMLParser(encoding="utf-8"),
        )
    except (etree.ParserError, ValueError):
        return False
    if tree is None:
        return False
    for element in list(tree.iter()):
        if not isinstance(element.tag, str):
            continue
        style = "".join((element.get("style") or "").split()).lower()
        classes = (element.get("class") or "").split()
        if (
            element.tag in ("script", "style", "template", "noscript", "head",
                            "label", "option", "select", "button")
            or "hidden" in element.attrib
            or element.get("aria-hidden") == "true"
            or "display:none" in style
            or "visibility:hidden" in style
            or any(cls in ("hidden", "sr-only", "visually-hidden", "d-none") for cls in classes)
        ):
            if element is tree:
                return False
            if element.getparent() is None:
                continue  # Already dropped with an ancestor.
            element.drop_tree()
    text = " ".join(tree.xpath("//text()")).casefold().replace("’", "'")
    return bool(_EMPTY_PAGE_RE.search(" ".join(text.split())))


def _local_day(when: datetime) -> date:
    """The owner's calendar day of a stored UTC time."""
    return when.replace(tzinfo=timezone.utc).astimezone().date()


async def _ask_for_map(prompt: str) -> str:
    """Ask the owner's form model for a site map (``backend/scraping/site_map.py``)."""
    from backend.llm import usage  # noqa: PLC0415 - only when a map has to be written
    from backend.monitor.shortlist import _models  # noqa: PLC0415 - cycle

    schema = {
        "type": "object", "additionalProperties": False,
        "properties": {name: {"type": "string"} for name in site_map.PARTS},
        "required": list(site_map.PARTS),
    }
    with usage.purpose("site map"):
        for model in await _models():
            return json.dumps(await model.complete_json(prompt, schema, timeout=120))
    raise RuntimeError("no model")


def _keywords(row: SearchSettings | None) -> list[str]:
    from backend.scheduler.batch_runner import _extract_json_list  # noqa: PLC0415 - cycle

    raw = _extract_json_list(row.keywords, "include") if row is not None else []
    return list(dict.fromkeys(" ".join(str(k).split()) for k in raw if str(k).strip()))


def _locations(row: SearchSettings | None) -> list[str]:
    from backend.scheduler.batch_runner import _extract_json_list  # noqa: PLC0415 - cycle

    raw = _extract_json_list(row.locations, "items") if row is not None else []
    places = list(dict.fromkeys(" ".join(str(p).split()) for p in raw if str(p).strip()))
    return places or [""]


def _country(source: JobSource, location: str) -> tuple[str, bool]:
    """(country code for the search address, whether it says where the jobs are)."""
    from backend.scraping.orchestrator import LOCATION_TO_COUNTRY  # noqa: PLC0415 - cycle

    configured = str((source.config or {}).get("country", "") or "").strip().lower()
    if len(configured) == 2 and configured.isalpha():
        return configured, True
    key = location.strip().lower()
    if key in LOCATION_TO_COUNTRY:
        return LOCATION_TO_COUNTRY[key], True
    codes = SITE_CONFIGS.get(source.name, {}).get("country_codes") or [""]
    return codes[0], False


class PacedSearch:
    """Owns the plan: tops it up, spends the budget tick by tick, and says where it stands."""

    def __init__(
        self,
        fetcher: "ScraplingFetcher",
        health: "SourceHealthTracker | None" = None,
        chrome: "ChromePostings | None" = None,
    ) -> None:
        self.fetcher = fetcher
        self.health = health
        self.chrome = chrome  # reads posting pages in the signed-in JobPilot Chrome
        self.last_status: Status | None = None
        self._running = False
        self._unread: dict[str, int] = {}  # per host, results pages in a row that were not read

    # ── The plan ──────────────────────────────────────────────────────────

    def search_url(self, source: JobSource, item: SearchPlanItem, max_age_days: int | None) -> str:
        code, _known = _country(source, item.location)
        return self.fetcher._build_search_url(
            base_url=source.url or "",
            site=source.name,
            keywords=[item.keyword] if item.keyword else [],
            location=item.location,
            country_code=code,
            max_age_days=max_age_days,
            page=item.page,
        )

    async def top_up(self, only: set[tuple[int, bool]] | None = None) -> PlanStatus:
        """Start the plan, or add what is missing to a plan that is under way.

        Every keyword x place of the search settings gets a search on each enabled board.
        Searches of keywords, places or boards that are no longer wanted are removed. While
        searches still wait, the ones already fetched are not asked for again: a second
        request during a cycle adds no request to a site. Sends nothing itself.
        *only*: the groups (board, in the signed-in Chrome or not) whose finished searches
        start again; None is all of them. One group that waits does not hold the other back.
        """
        now = naive_utc_now()
        # One at a time: two refreshes at once must not both insert the same search.
        async with poller._write_lock(), AsyncSessionLocal() as db:
            row = (await db.scalars(select(SearchSettings).limit(1))).first()
            sources = [
                s
                for s in (await db.scalars(select(JobSource).where(JobSource.enabled))).all()
                if is_paced(s)
            ]
            wanted = [
                (source.id, keyword, place)
                for keyword in _keywords(row)
                for place in _locations(row)
                for source in sources
            ]
            wanted_keys = set(wanted)
            items = list((await db.scalars(select(SearchPlanItem))).all())
            known = {(i.source_id, i.keyword, i.location): i for i in items if i.page == 1}
            by_id = {source.id: source for source in sources}
            under_way: set[tuple[int, bool]] = set()  # groups with searches that still wait
            off_since = (await autopilot.load(db)).stopped_since
            for item in items:
                if (item.source_id, item.keyword, item.location) not in wanted_keys:
                    await db.delete(item)
                elif item.pending and (
                    off_since is None or item.requested_at and item.requested_at > off_since
                ):
                    under_way.add((item.source_id, self._in_chrome(by_id[item.source_id], item)))
            for key in wanted:
                item = known.get(key)
                if item is None:
                    db.add(SearchPlanItem(
                        source_id=key[0], keyword=key[1], location=key[2], page=1,
                        pending=True, requested_at=now,
                    ))
                    continue
                group = key[0], self._in_chrome(by_id[key[0]], item)
                if group not in under_way and (only is None or group in only):
                    item.pending, item.requested_at, item.fail_count = True, now, 0
            await db.commit()
        status = await self.status()
        self.last_status = Status(message=status.text, progress=_progress(status))
        return status

    @staticmethod
    def _new_day(searches: list[SearchPlanItem], hours: float) -> bool:
        """Whether these searches of the signed-in Chrome are due by the calendar: once a day
        at most, counted from the day they were asked for. Not so many hours after the last
        page, which would move them later each day."""
        times = [i.requested_at or i.last_fetched_at for i in searches]
        asked = max((t for t in times if t is not None), default=None)
        return asked is None or (
            (_local_day(naive_utc_now()) - _local_day(asked)).days >= max(1, round(hours / 24))
        )

    async def _repeat_if_due(self) -> None:
        async with AsyncSessionLocal() as db:
            if (hours := (await autopilot.load(db)).repeat_hours) <= 0:
                return
            rows = (
                await db.execute(
                    select(SearchPlanItem, JobSource)
                    .join(JobSource, JobSource.id == SearchPlanItem.source_id)
                    .where(JobSource.enabled)
                )
            ).all()
        # Each group by itself: a board that keeps refusing must not hold the others back,
        # nor a Chrome that is away the signed-out searches of the same board.
        groups: dict[tuple[int, bool], list[SearchPlanItem]] = {}
        names = {}
        for item, source in rows:
            if is_paced(source):
                groups.setdefault((source.id, self._in_chrome(source, item)), []).append(item)
                names[source.id] = source.name
        now, due = naive_utc_now(), set()
        for group, searches in groups.items():
            if any(item.pending for item in searches):
                continue
            if group[1]:
                waited = self._new_day(searches, hours) and chrome_reader.search_hours(
                    names[group[0]], chrome_reader._local_now()
                )
            else:
                # A search that failed was asked for too: it waits as long.
                last = max((t for item in searches
                            for t in (item.last_fetched_at, item.requested_at) if t), default=None)
                waited = last is None or now - last >= timedelta(hours=hours)
            if waited:
                due.add(group)
        if due:
            logger.info("Search plan: %d boards start again after %.1f h", len(due), hours)
        if due or not groups:
            await self.top_up(only=due)

    # ── One tick ──────────────────────────────────────────────────────────

    async def tick(self) -> None:
        """Send at most one signed-out request per site, when its budget allows one, and
        read at most one posting page per site in the signed-in Chrome. Never raises."""
        if self._running:
            return
        self._running = True
        try:
            async with AsyncSessionLocal() as db:
                if await autopilot.asleep(db):
                    return
            await self._repeat_if_due()
            await self._search_in_chrome()
            searches = await self._next_searches()
            budgets = {row.host: row for row in await budget.snapshot()}
            signed_out = await budget.enriched_today() < settings.ENRICH_DAILY_MAX
            readings = await self._next_readings(signed_out)
            for host in sorted(set(searches) | set(readings)):
                match_id, path = readings.get(host, (0, ""))
                try:
                    # Its own budget: the signed-out request of this tick is a search.
                    if path == IN_CHROME:
                        await self._read_in_chrome(match_id)
                        # The signed-in read is the only way to read this site's postings.
                        # When the Chrome is away or busy nothing was opened; the posting
                        # waits for the Chrome and is never fetched signed out.
                        path = ""
                except budget.BudgetWait:
                    pass  # another caller was first: nothing was opened
                except Exception as exc:  # noqa: BLE001 - one site must not stop the others
                    logger.warning("Search plan: %s failed: %s", host, type(exc).__name__)
                if await budget.waits(host) is not None:
                    continue
                state = budgets.get(host)
                read = path == TAKING_TURNS and (
                    host not in searches or getattr(state, "last_kind", "") == "search"
                )
                if read and host in searches and getattr(state, "block_kind", None) == "enrich":
                    # The site refused the last posting page: the searches go first, so
                    # that a site that only refuses postings does not hold them back.
                    read = False
                try:
                    if read:
                        await self._read_posting(match_id)
                    elif host in searches:
                        await self._search(searches[host])
                except budget.BudgetWait:
                    continue  # another caller was first: nothing was sent
                except Exception as exc:  # noqa: BLE001 - one site must not stop the others
                    logger.warning("Search plan: %s failed: %s", host, type(exc).__name__)
        except Exception as exc:  # noqa: BLE001 - the scheduler must keep ticking
            logger.warning("Search plan: tick could not finish: %s", type(exc).__name__)
        finally:
            self._running = False

    def _chrome_url(self, source: JobSource, item: SearchPlanItem, max_age: int | None) -> str:
        """The address of this search in the signed-in Chrome, or "" when it runs signed out:
        the board is not searched there, or the place has no known code."""
        if self.chrome is None or not self.chrome.searches(source.name):
            return ""
        return chrome_reader.results_url(
            source.name, item.keyword, item.location, max_age, item.page
        )

    def _in_chrome(self, source: JobSource, item: SearchPlanItem) -> bool:
        return bool(self._chrome_url(source, item, None))

    async def _next_searches(self, in_chrome: bool = False) -> dict[str, int]:
        """Per site, the search that waits and was fetched longest ago (never first).
        ``in_chrome``: the ones of the signed-in Chrome, else only the signed-out ones.

        First pages come before further pages, so that every keyword and place is reached
        before any of them is read deeper.
        """
        async with AsyncSessionLocal() as db:
            row = (await db.scalars(select(SearchSettings).limit(1))).first()
            max_age = getattr(row, "max_job_age_days", None)
            rows = (
                await db.execute(
                    select(SearchPlanItem, JobSource)
                    .join(JobSource, JobSource.id == SearchPlanItem.source_id)
                    .where(SearchPlanItem.pending, JobSource.enabled)
                    .order_by(
                        SearchPlanItem.page,
                        SearchPlanItem.last_fetched_at.is_not(None),
                        SearchPlanItem.last_fetched_at,
                        SearchPlanItem.id,
                    )
                )
            ).all()
        first: dict[str, int] = {}
        for item, source in rows:
            if not is_paced(source):
                continue
            if self._in_chrome(source, item) != in_chrome:
                continue
            if in_chrome:
                first.setdefault(source.name, item.id)
                continue
            try:
                host = budget.site_key(self.search_url(source, item, max_age))
            except ValueError:
                continue
            first.setdefault(host, item.id)
        return first

    def _unreadable_now(self, name: str) -> bool:
        """Whether opening another results page is pointless: no map could be written a short
        while ago, and there is none, or the last two pages were not read."""
        host = f"www.{name}.com"
        return site_map.paused(host) and (
            site_map.load(host) is None or self._unread.get(host, 0) >= 2
        )

    async def _search_in_chrome(self) -> None:
        """Open at most one results page per board in the signed-in Chrome, when it is the
        time for it. A failure here never stops the signed-out requests of the tick."""
        for name, item_id in (await self._next_searches(in_chrome=True)).items():
            try:
                if self.chrome is not None and not self._unreadable_now(name) and (
                    await self.chrome.search_state(name) == chrome_reader.READY
                ):
                    await self._search_page(item_id)
            except budget.BudgetWait:
                continue  # another caller was first: nothing was opened
            except Exception as exc:  # noqa: BLE001 - one site must not stop the others
                logger.warning("Search plan: %s failed: %s", name, type(exc).__name__)
                await self._mark(item_id, error=type(exc).__name__, failed=True)

    async def _search_page(self, item_id: int) -> None:
        """One search in the signed-in Chrome. Code reads the page with the site's saved map;
        a model is asked only when there is no map, or the map no longer reads the page."""
        async with AsyncSessionLocal() as db:
            item = await db.get(SearchPlanItem, item_id)
            source = await db.get(JobSource, item.source_id) if item else None
            row = (await db.scalars(select(SearchSettings).limit(1))).first()
        if item is None or source is None or not item.pending or self.chrome is None:
            return
        max_age = getattr(row, "max_job_age_days", None)
        url = self._chrome_url(source, item, max_age)
        if not url:
            return
        name = SITE_CONFIGS.get(source.name, {}).get("display_name") or source.name
        what = f"{name} in the JobPilot Chrome, “{item.keyword}” in {item.location}"
        outcome = await self.chrome.search(url, source.name)
        if outcome.kind in ("busy", "away", "cut"):
            return  # not searched: it waits for the Chrome
        if outcome.kind == "objection":
            until = _local(outcome.until) if outcome.until else "tomorrow"
            await self._mark(item_id, error=f"The site showed {outcome.note}", keep=True)
            self._health(source.name, "error", error=f"Blocked: {outcome.note}")
            await self._say(f"{what}: {outcome.note}. Nothing is opened there before {until}.")
            return
        if outcome.kind != "read":
            await self._mark(item_id, error="The results page was not shown", failed=True)
            await self._say(f"{what}: the results page was not shown.")
            return
        page, host = outcome.page, site_map.host_of(url)
        mapped = site_map.load(host) is not None
        jobs, problem = site_map.read_saved(page, host, source.name)
        # "No result" counts only from a page without a list, on a site whose map has worked:
        # a full page can say it about a filter, or stand in a layout that is new.
        if not jobs and mapped and _says_empty(page) and not site_map.lists_ids(page):
            problem = ""
        elif not jobs and not (mapped and item.fail_count == 0):
            # With a map, a page is opened once more before a model is asked: it may only
            # have been slow.
            jobs, problem = await site_map.read(page, host, source.name, _ask_for_map)
        if problem:
            # Not read is never "0 jobs".
            self._unread[host] = self._unread.get(host, 0) + 1
            await self._mark(item_id, error=f"The page was not read: {problem}", failed=True)
            self._health(source.name, "error", error=problem)
            await self._say(f"{what}: the page was not read. {problem}")
            return
        self._unread[host] = 0
        await self._found(source, item, jobs, max_age, what)

    async def _search(self, item_id: int) -> None:
        async with AsyncSessionLocal() as db:
            item = await db.get(SearchPlanItem, item_id)
            source = await db.get(JobSource, item.source_id) if item else None
            row = (await db.scalars(select(SearchSettings).limit(1))).first()
        if item is None or source is None or not item.pending:
            return
        max_age = getattr(row, "max_job_age_days", None)
        url = self.search_url(source, item, max_age)
        name = SITE_CONFIGS.get(source.name, {}).get("display_name") or source.name
        what = f"{name}, “{item.keyword}”" + (f" in {item.location}" if item.location else "")
        try:
            html = await self.fetcher.fetch_page(url, site=source.name, kind="search")
        except budget.BudgetWait:
            raise
        except SiteBlocked as exc:
            # The search keeps its place in the plan, behind the others; the budget now
            # holds the site back.
            await self._mark(item_id, error=str(exc), keep=True)
            self._health(source.name, "error", error=f"Blocked: {exc}")
            await self._say(f"{what}: {exc}.")
            return
        except Exception as exc:  # noqa: BLE001 - no answer: tried again, behind the others
            await self._mark(item_id, error=f"{type(exc).__name__}: {exc}", failed=True)
            self._health(source.name, "error", error=str(exc))
            await self._say(f"{what}: the page could not be fetched.")
            return
        try:
            jobs = await self.fetcher.read_listing(html, site=source.name, url=url)
        except Exception as exc:  # noqa: BLE001 - asking the site again would not read it
            await self._mark(item_id, error=f"{type(exc).__name__}: {exc}")
            self._health(source.name, "error", error=str(exc))
            await self._say(f"{what}: the page could not be read.")
            return
        if not jobs and boards.has_card_reader(source.name) and (
            boards.read_cards(source.name, html, url) is None
        ):
            # Neither cards nor the "no result" marker, and the model found no job either:
            # this is a page that was not read, not a search without result.
            error = "The page was not recognised and no job was read from it"
            await self._mark(item_id, error=error)
            self._health(source.name, "error", error=error)
            await self._say(f"{what}: the page was not recognised.")
            return
        if not jobs and not boards.has_card_reader(source.name) and not _says_empty(html):
            # No reader for this board and the page does not say there is no result:
            # a page that was not read, not a search without result.
            error = "No job was read and the page does not say that there is none"
            await self._mark(item_id, error=error)
            self._health(source.name, "error", error=error)
            await self._say(f"{what}: the page was not recognised.")
            return
        await self._found(source, item, jobs, max_age, what)

    async def _found(
        self, source: JobSource, item: SearchPlanItem, jobs: list[RawJob],
        max_age: int | None, what: str,
    ) -> None:
        """Store the jobs of one search that was read, and say so."""
        code, known = _country(source, item.location)
        found, new = await store_cards(source.id, jobs, code if known else "", max_age)
        size = boards.PAGE_SIZE.get(source.name, 10)
        pages = max(1, min(int((source.config or {}).get("max_pages", 1) or 1), MAX_PAGES))
        more = found >= size and new > 0 and item.page < pages
        await self._mark(item.id, found=found, new=new, next_page=more)
        self._health(source.name, "ok" if found else "empty", job_count=found)
        await self._say(
            f"{what}: {found} job{'s' * (found != 1)} found, {new} new match{'es' * (new != 1)}."
        )

    async def _mark(
        self,
        item_id: int,
        *,
        found: int | None = None,
        new: int | None = None,
        error: str | None = None,
        keep: bool = False,
        failed: bool = False,
        next_page: bool = False,
    ) -> None:
        """Record one attempt. ``keep``: it still waits. ``failed``: it waits until it has
        failed ``MAX_ITEM_FAILS`` times. Every attempt moves it behind the others."""
        now = naive_utc_now()
        async with AsyncSessionLocal() as db:
            item = await db.get(SearchPlanItem, item_id)
            if item is None:
                return
            item.last_fetched_at = now
            item.last_error = error[:MAX_ERROR_CHARS] if error else None
            if error is None:
                item.pending, item.fail_count = False, 0
                item.last_found, item.last_new = found, new
            elif failed:
                item.fail_count += 1
                item.pending = item.fail_count < MAX_ITEM_FAILS
            else:
                item.pending = keep
            if next_page:
                following = (
                    await db.scalars(
                        select(SearchPlanItem).where(
                            SearchPlanItem.source_id == item.source_id,
                            SearchPlanItem.keyword == item.keyword,
                            SearchPlanItem.location == item.location,
                            SearchPlanItem.page == item.page + 1,
                        )
                    )
                ).first()
                if following is None:
                    following = SearchPlanItem(
                        source_id=item.source_id,
                        keyword=item.keyword,
                        location=item.location,
                        page=item.page + 1,
                    )
                    db.add(following)
                # Part of the same request: after a switch to Off it is not a new one.
                following.pending, following.fail_count = True, 0
                following.requested_at = item.requested_at or now
            await db.commit()

    # ── Descriptions ──────────────────────────────────────────────────────

    async def _reading_path(self, host: str, url: str, signed_out: bool) -> str | None:
        """How a posting page of this site is read now, or None when none is read now.

        In the signed-in Chrome when the owner allowed it for the site and that Chrome can be
        used (``READY``). While that reader only waits for its own pace (``WAIT``: the wait
        between two reads, or the day's number is used) the posting is a pending signed-in read
        and waits. When the reader is allowed but the Chrome is busy or away (``BUSY``/``AWAY``:
        a form has it, no Chrome, not signed in, stopped after an objection) the posting still
        waits for the Chrome: a signed-in site is never downgraded to a signed-out request.
        Only where the owner did not allow the signed-in reader (``OFF``) is the posting read
        signed out, in turn with the searches. ``signed_out``: the day's signed-out posting
        pages are not used up.
        """
        state = await self.chrome.state(url) if self.chrome is not None else chrome_reader.OFF
        if state == chrome_reader.READY:
            return IN_CHROME
        if state != chrome_reader.OFF:
            # WAIT, BUSY or AWAY: a signed-in site whose reader cannot be used now. The read
            # waits; it is never converted into a signed-out request.
            return None
        if not signed_out or await budget.waits(host) is not None:
            return None
        return TAKING_TURNS

    async def _kept_for_searches(self, db, url: str) -> bool:
        """Whether what is left of the day's signed-in pages is needed for the searches."""
        rows = (await db.execute(
            select(SearchPlanItem, JobSource)
            .join(JobSource, JobSource.id == SearchPlanItem.source_id)
            .where(JobSource.enabled, JobSource.name == boards.site_of(url))
        )).all()
        searches = [item for item, source in rows if self._in_chrome(source, item)]
        hours = (await autopilot.load(db)).repeat_hours
        due = hours > 0 and self._new_day(searches, hours)
        waiting = sum(item.pending or due for item in searches)
        key = budget.signed_in_key(url)
        used = (await db.scalars(select(HostBudget).where(HostBudget.host == key))).first()
        count = used.day_count if used is not None and used.day == naive_utc_now().date() else 0
        return waiting > 0 and count + waiting >= settings.CHROME_READ_DAILY

    async def _next_readings(self, signed_out: bool = True) -> dict[str, tuple[int, str]]:
        """Per site whose posting pages can be read now, the match whose description is
        read next (approved titles first, then the best title rank, then the newest) and
        how it is read.

        Nothing is read while enough work already waits for the owner (``reading_is_throttled``:
        the actionable demand is met, or the undecided backlog is at its cap), and never for a
        match whose title already breaks a criterion the owner gave.
        """
        async with AsyncSessionLocal() as db:
            row = (await db.scalars(select(SearchSettings).limit(1))).first()
            throttled, _actionable, _undecided = await reading_is_throttled(db, row)
            if throttled:
                return {}
            rows = (await db.execute(_reading_candidates().limit(CANDIDATE_LIMIT))).all()
            criteria = (row.criteria if row else None) or {}
            by_host: dict[str, list] = {}
            for match, job, config in rows:
                host = _reading_host(job, config, criteria)
                # On a site that is read in the signed-in Chrome, a link that is no posting
                # there can never be read: it must not take the turn of the others.
                if host is not None and not (
                    self.chrome is not None and self.chrome.allowed(job.url or "")
                    and boards.member_posting_url(job.url or "") is None
                ):
                    by_host.setdefault(host, []).append((match, job))
            best: dict[str, tuple[int, str]] = {}
            for host, pairs in by_host.items():
                path = await self._reading_path(host, pairs[0][1].url or "", signed_out)
                if path is None or path == IN_CHROME and await self._kept_for_searches(
                    db, pairs[0][1].url or ""
                ):
                    continue
                matcher = await load_matcher(db)
                filters = await poller._load_filters(db)
                for match, job in pairs:
                    match.pre_score = matcher.title_rank(raw_to_details(job), filters, criteria)
                top = max(pairs, key=lambda pair: (
                    pair[0].triage == "title_only"
                    and (pair[0].triage_model or "").startswith("title:")
                    and len(pair[0].triage_model or "") > len("title:"),
                    pair[0].pre_score or 0.0, pair[0].id,
                ))
                best[host] = (top[0].id, path)
            if best:
                async with poller._write_lock():
                    await db.commit()  # the ranks, for the queue's order
        return best

    async def _read_in_chrome(self, match_id: int) -> str:
        """Read the posting of one match in the signed-in JobPilot Chrome. Returns how the
        read ended (``backend/scraping/chrome_reader.py#Outcome``)."""
        async with AsyncSessionLocal() as db:
            match = await db.get(JobMatch, match_id)
            job = await db.get(Job, match.job_id) if match else None
        url = sanitize_url(job.url or "") if job is not None else ""
        if match is None or job is None or not url or self.chrome is None:
            return ""
        outcome = await self.chrome.read(url)
        if outcome.kind == "read" and outcome.posting is not None:
            saved = await self._save_reading(
                match_id, outcome.posting.text, job.description,
                apply_method=outcome.posting.apply_method,
            )
            if saved:
                await self._say(f"Description read in the JobPilot Chrome: {job.title[:60]}.")
        elif outcome.kind == "no_answer":
            # The page did not load: not a try of this posting, but others go first. A
            # failure of the reader itself is a try, so that one posting is not opened for ever.
            await self._save_reading(match_id, None, None, tried=outcome.tried)
        elif outcome.kind == "no_text":
            await self._save_reading(match_id, None, None)
        elif outcome.kind == "objection":
            if outcome.tried:
                await self._save_reading(match_id, None, None)
            name = SITE_CONFIGS.get(boards.site_of(url) or "", {}).get("display_name") or "The site"
            until = _local(outcome.until) if outcome.until else "tomorrow"
            logger.warning(
                "Search plan: %s showed %s in the JobPilot Chrome: no posting is read there "
                "before %s", name, outcome.note, until,
            )
            await self._say(
                f"{name} showed {outcome.note} in the JobPilot Chrome: no posting is read "
                f"there before {until}."
            )
        # "busy" and "away": nothing was opened. "cut": a form started during the read.
        return outcome.kind

    async def _read_posting(self, match_id: int) -> None:
        async with AsyncSessionLocal() as db:
            match = await db.get(JobMatch, match_id)
            job = await db.get(Job, match.job_id) if match else None
        if match is None or job is None:
            return
        url = sanitize_url(job.url or "")
        if not url:
            await self._save_reading(match_id, None, None)
            return
        if self.chrome is not None and self.chrome.allowed(url):
            # The final dispatch boundary: a signed-in site's posting is only ever read in the
            # signed-in Chrome. If routing reached here for such a site (the Chrome became
            # unavailable mid-operation), the read waits for the Chrome; nothing is sent
            # signed out.
            return
        text: str | None = None
        html: str | None = None
        try:
            html = await self.fetcher.fetch_page(url, site=boards.site_of(url) or "", kind="enrich")
            text = await self.fetcher.read_posting(html, boards.site_of(url))
        except budget.BudgetWait:
            raise
        except SiteBlocked as exc:
            # The site refused: the budget holds it back, and the posting was not tried.
            logger.warning("Search plan: posting page refused: %s", exc)
            await self._say(f"A posting page was refused: {exc}.")
            return
        except Exception as exc:  # noqa: BLE001 - a page that cannot be read stays title-only
            logger.warning("Search plan: posting page not read: %s", type(exc).__name__)
            if html is None:
                # No answer from the site: not a try of this posting, but others go first.
                await self._save_reading(match_id, None, None, tried=False)
                return
        saved = await self._save_reading(match_id, text, job.description)
        if saved:
            await self._say(f"Description read: {job.title[:60]}.")

    async def _save_reading(
        self,
        match_id: int,
        text: str | None,
        seen: str | None,
        *,
        tried: bool = True,
        apply_method: str = "",
    ) -> bool:
        """Count the attempt; store a description that is long enough and rescore the match.

        ``tried=False``: the site gave no answer. The posting is not counted as tried, and
        it is asked for again after the usual delay, behind the others.

        ``apply_method``: what the posting page says about how to apply. It is stored for
        a job whose apply link is still the board's own.

        The shortlist then judges the match: a ``title_only`` match that now has a text is
        one of its candidates.
        """
        async with poller._write_lock(), AsyncSessionLocal() as db:
            match = await db.get(JobMatch, match_id)
            job = await db.get(Job, match.job_id) if match else None
            if match is None or job is None:
                return False
            match.enrich_tries += 1 if tried else 0
            match.enriched_at = naive_utc_now()
            # Only where nothing is known yet: what another reader concluded is kept.
            if (
                apply_method
                and (job.apply_method or "unknown") == "unknown"
                and (not job.apply_url or job.apply_url == job.url or is_aggregator(job.apply_url))
            ):
                job.apply_method = apply_method
            stored = False
            text = (text or "").strip()
            if (
                len(text) >= PROVISIONAL_MIN_CHARS
                and len(text) > len((job.description or "").strip())
                and (job.description or "") == (seen or "")  # nobody wrote a text meanwhile
            ):
                job.description = text
                matcher = await load_matcher(db)
                filters = await poller._load_filters(db)
                poller.rescore_match(match, job, matcher, filters)
                stored = True
            await db.commit()
            return stored

    # ── Status ────────────────────────────────────────────────────────────

    async def status(self) -> PlanStatus:
        """What was found, what is new, what waits and until when, in numbers and in words."""
        now = naive_utc_now()
        status = PlanStatus()
        async with AsyncSessionLocal() as db:
            row = (await db.scalars(select(SearchSettings).limit(1))).first()
            criteria = (row.criteria if row else None) or {}
            max_age = getattr(row, "max_job_age_days", None)
            items = (await db.execute(
                select(SearchPlanItem, JobSource)
                .join(JobSource, JobSource.id == SearchPlanItem.source_id)
                .where(JobSource.enabled)
                .order_by(SearchPlanItem.id)
            )).all()
            reading_hosts: set[str] = set()
            for _match, job, config in (
                await db.execute(_reading_candidates().limit(CANDIDATE_LIMIT))
            ).all():
                host = _reading_host(job, config, criteria)
                if host is not None:
                    reading_hosts.add(host)
                    status.to_read += 1
            throttled, actionable, undecided = await reading_is_throttled(db, row)
            asleep = await autopilot.asleep(db)
            budgets = {r.host: r for r in (await db.scalars(select(HostBudget))).all()}
        today = [r for r in budgets.values() if r.day == now.date()]
        status.read_today = sum(r.day_enriched for r in today)
        # The day's number counts the signed-out posting pages only.
        signed_out_today = sum(
            r.day_enriched for r in today if not r.host.endswith(budget.SIGNED_IN)
        )
        reading = bool(status.to_read) and not throttled and (
            signed_out_today < settings.ENRICH_DAILY_MAX
        )
        tomorrow = datetime.combine(now.date() + timedelta(days=1), datetime.min.time())
        form = self.chrome is not None and await self.chrome.held_by_a_form()

        def in_chrome(name: str, host: str) -> tuple[bool, str]:
            """(whether this site's posting pages are read in the signed-in Chrome now, what
            to say about that reader). Moves ``next_at`` to its next read."""
            if self.chrome is None or not self.chrome.allowed(f"https://{host}/"):
                return False, ""
            reads = budgets.get(budget.signed_in_key(host))
            stopped = max(
                [t for t in (reads.blocked_until, reads.stopped_until) if t is not None],
                default=None,
            ) if reads is not None else None
            if reads is not None and stopped is not None and stopped > now:
                # The owner sees why and until when; the posting waits, never read signed out.
                return False, (
                    f"{name} showed {reads.last_note or 'a refusal'} in the JobPilot Chrome: "
                    f"no posting is read there before {_local(stopped)}"
                )
            away = self.chrome.away(f"https://{host}/")
            if away is not None and away[1] is not None:
                # A stop that the budget row does not hold yet.
                return False, f"{name} {away[0]}: no posting is read there before {_local(away[1])}"
            if away is not None or form:
                why = away[0] if away is not None else "a form has the JobPilot Chrome"
                waiting = host in reading_hosts and not throttled
                return False, (
                    f"{name} postings wait for the JobPilot Chrome: {why}" if waiting else ""
                )
            if host not in reading_hosts or throttled:
                return True, ""
            text, until = f"{name} postings are read in the JobPilot Chrome", None
            if reads is not None and reads.day == now.date() and (
                reads.day_count >= settings.CHROME_READ_DAILY
            ):
                text, until = f"{text}, the day's {settings.CHROME_READ_DAILY} are used", tomorrow
            elif reads is not None and reads.next_allowed_at and reads.next_allowed_at > now:
                until = reads.next_allowed_at
                text = f"{text}, next at {_local(until)}"
            if until is not None:
                status.next_at = min(status.next_at or until, until)
            return True, text

        def hold(host: str) -> tuple[datetime | None, str]:
            """(until when the site is not asked, the reason in words)."""
            budget_row = budgets.get(host)
            if budget_row is None:
                return None, ""
            stopped = max(
                [t for t in (budget_row.blocked_until, budget_row.stopped_until) if t is not None],
                default=None,
            )
            if stopped and stopped > now:
                return stopped, (
                    f"refused a request ({budget_row.last_note or 'refusal'}), "
                    f"nothing is sent to it before {_local(stopped)}"
                )
            if (budget_row.day == now.date()
                    and budget_row.day_count >= settings.BOARD_DAILY_REQUESTS):
                return tomorrow, (
                    f"the day's {settings.BOARD_DAILY_REQUESTS} requests are used, "
                    f"it continues after {_local(tomorrow)}"
                )
            if budget_row.next_allowed_at and budget_row.next_allowed_at > now:
                return budget_row.next_allowed_at, f"next at {_local(budget_row.next_allowed_at)}"
            return None, ""

        def chrome_wait(name: str) -> str:
            """When the searches of this board in the signed-in Chrome go on, in words."""
            address, clock = f"https://www.{name}.com/", chrome_reader._local_now()
            reads = budgets.get(budget.signed_in_key(address))
            away = self.chrome.away(address) if self.chrome is not None else None
            stopped = max((t for t in (reads.blocked_until, reads.stopped_until) if t),
                          default=None) if reads is not None else None
            if reads is not None and stopped is not None and stopped > now:
                why = f"{reads.last_note or 'a refusal'} was shown, until {_local(stopped)}"
            elif away is not None:
                why = away[0]
            elif form:
                why = "a form has it"
            elif self._unreadable_now(name):
                why = "its pages cannot be read now"
            else:
                start = chrome_reader.search_start(name, clock.date())
                if clock < start:
                    return f"in the JobPilot Chrome from {start:%H:%M}"
                if chrome_reader.search_hours(name, clock):
                    return "under way in the JobPilot Chrome"
                start = chrome_reader.search_start(name, clock.date() + timedelta(days=1))
                return f"in the JobPilot Chrome from tomorrow {start:%H:%M}"
            return f"held back in the JobPilot Chrome: {why}"

        # One sentence per board, in the plan's order.
        boards_seen: dict[int, dict] = {}
        for item, source in items:
            if not is_paced(source):
                continue
            entry = boards_seen.setdefault(source.id, {
                "name": SITE_CONFIGS.get(source.name, {}).get("display_name") or source.name,
                "done": 0, "waiting": 0, "failed": 0, "host": None, "chrome": 0,
                "source": source.name,
            })
            status.total += 1
            if entry["host"] is None:
                try:
                    entry["host"] = budget.site_key(self.search_url(source, item, max_age))
                except ValueError:
                    pass
            if item.pending:
                entry["waiting"] += 1
                entry["chrome"] += self._in_chrome(source, item)
                status.waiting += 1
            elif item.last_error:
                entry["failed"] += 1
                status.failed += 1
            elif item.requested_at and item.last_fetched_at and (
                item.last_fetched_at >= item.requested_at
            ):
                entry["done"] += 1
                status.done += 1
                status.found += item.last_found or 0
                status.new += item.last_new or 0
        parts = ["Automation is off"] if asleep else []
        signed_out_hosts: set[str] = set()  # sites whose posting pages are asked for signed out
        if not boards_seen:
            parts.append("No board search is planned: add a search keyword and enable a job board")
        for entry in boards_seen.values():
            asked = entry["done"] + entry["waiting"] + entry["failed"]
            counts = f"{entry['done']} of {asked} search{'es' * (asked != 1)} done"
            if entry["failed"]:
                counts += f", {entry['failed']} failed (asked again at the next scan)"
            until, why = hold(entry["host"]) if entry["host"] else (None, "")
            signed_in_site = bool(entry["host"]) and self.chrome is not None and (
                self.chrome.allowed(f"https://{entry['host']}/")
            )
            chrome, chrome_text = (
                in_chrome(entry["name"], entry["host"]) if entry["host"] else (False, "")
            )
            if entry["host"] in reading_hosts and not signed_in_site:
                signed_out_hosts.add(entry["host"])
            if entry["waiting"] == entry["chrome"]:  # none waits for a signed-out request
                reads = reading and entry["host"] in signed_out_hosts
                if reads and until is not None:
                    status.next_at = min(status.next_at or until, until)
                if reads and why and not why.startswith("next at"):
                    parts.append(f"{entry['name']} {why}: {counts}")  # descriptions wait
                else:
                    parts.append(f"{entry['name']}: {counts}")
            else:
                if until is not None:
                    status.next_at = min(status.next_at or until, until)
                if why.startswith("next at") or not why:
                    when = why or "next within a minute"
                    parts.append(f"{entry['name']} allows few requests: {counts}, {when}")
                else:
                    parts.append(f"{entry['name']} {why}: {counts}")
            if entry["chrome"]:
                parts.append(
                    f"{entry['chrome']} search{'es' * (entry['chrome'] != 1)} "
                    f"{chrome_wait(entry['source'])}"
                )
            if chrome_text:
                parts.append(chrome_text)
        if boards_seen:
            parts.append(
                f"{status.found} job{'s' * (status.found != 1)} found, "
                f"{status.new} new match{'es' * (status.new != 1)}"
            )
        if status.to_read or status.read_today:
            text = (
                f"{status.read_today} posting page{'s' * (status.read_today != 1)} asked for "
                f"today, {status.to_read} match{'es wait' if status.to_read != 1 else ' waits'} "
                f"for a description"
            )
            if throttled and status.to_read:
                if actionable >= actionable_enough(row):
                    text += f" (none is read while {actionable} jobs are ready to apply)"
                else:
                    text += f" (none is read while {undecided} undecided jobs wait for you)"
            elif signed_out_hosts and signed_out_today >= settings.ENRICH_DAILY_MAX:
                text += " (the day's number is reached)"
            parts.append(text)
        status.text = "; ".join(parts) + "."
        return status

    async def _say(self, event: str) -> None:
        """Broadcast what just happened and where the plan stands; keep it for the route."""
        try:
            status = await self.status()
            # Where the plan stands comes first: a status bar shows the start of a message.
            message = f"{status.text} Last: {event}"
            self.last_status = Status(message=message, progress=_progress(status))
            from backend.api.ws import broadcast_status  # noqa: PLC0415 - optional at import

            await broadcast_status(message, progress=_progress(status))
        except Exception as exc:  # noqa: BLE001 - a status that fails changes nothing
            logger.warning("Search plan: status not sent: %s", type(exc).__name__)

    def _health(self, name: str, outcome: "Outcome", **kwargs) -> None:
        if self.health is not None:
            self.health.record(name, outcome=outcome, **kwargs)


def _progress(status: PlanStatus) -> float:
    asked = status.done + status.waiting
    return 1.0 if not asked else round(status.done / asked, 2)


def _reading_candidates():
    """New matches without a usable description that were tried fewer than ENRICH_TRIES times."""
    again = naive_utc_now() - ENRICH_RETRY_AFTER
    return (
        select(JobMatch, Job, JobSource.config)
        .join(Job, Job.id == JobMatch.job_id)
        .outerjoin(JobSource, JobSource.id == Job.source_id)
        .where(
            JobMatch.status == "new",
            func.coalesce(JobMatch.triage, "").not_in(["closed", "skip"]),
            func.length(func.trim(func.coalesce(Job.description, ""))) < PROVISIONAL_MIN_CHARS,
            JobMatch.enrich_tries < ENRICH_TRIES,
            (JobMatch.enriched_at.is_(None)) | (JobMatch.enriched_at < again),
        )
        .order_by(
            and_(
                JobMatch.triage == "title_only",
                func.coalesce(JobMatch.triage_model, "").like("title:_%"),
            ).desc(),
            JobMatch.pre_score.is_(None), JobMatch.pre_score.desc(), JobMatch.id.desc(),
        )
    )


def _reading_host(job: Job, config: dict | None, criteria: dict | None = None) -> str | None:
    """The site whose budget pays for reading this posting, or None when it is not read here:
    no usable link, a title that already breaks a criterion the owner gave, a posting the
    shortlist reads from a public endpoint, or a site whose posting pages have no reader."""
    url = sanitize_url(job.url or "")
    if not url or posting_ref(job.apply_url) or posting_ref(url):
        return None
    if (config or {}).get("adapter") in DETAIL_ADAPTERS and job.external_id:
        return None
    if boards.site_of(url) is None or title_fails(job.title or "", criteria):
        return None
    try:
        return budget.site_key(url)
    except ValueError:
        return None


# The undecided (unjudged) described backlog may grow to this many days of
# applications before it, too, throttles reading: large enough that an ordinary backlog never
# does, bounded so that reading cannot run away storing jobs nobody will act on.
UNDECIDED_CAP_DAYS = 10


def _daily_limit(row: SearchSettings | None) -> int:
    return int(getattr(row, "daily_limit", None) or DAILY_LIMIT)


def actionable_enough(row: SearchSettings | None) -> int:
    """Enough actionable demand waiting for the owner: three days of applications."""
    return 3 * _daily_limit(row)


def undecided_cap(row: SearchSettings | None) -> int:
    """The most undecided described matches that may wait before reading is throttled too."""
    return UNDECIDED_CAP_DAYS * _daily_limit(row)


async def actionable_waiting(db) -> int:
    """How many matches the prepare queue can act on but has not queued yet: the real autopilot
    eligibility (``backend/applier/autopilot.py#_untried`` for ``apply``). Counting only these,
    a backlog of ``maybe`` matches — which autopilot never picks — no longer shuts discovery
    while nothing is applied."""
    from backend.applier import autopilot  # noqa: PLC0415 - import cycle

    apply_left, _maybe_left = await autopilot.left_to_pick(db)
    return apply_left


async def undecided_waiting(db) -> int:
    """New described matches not yet resolved: ``title_only`` with a text now, or not
    judged yet. ``maybe`` counts as decided. Bounded by ``undecided_cap``."""
    return int(await db.scalar(
        select(func.count()).select_from(JobMatch).join(Job, Job.id == JobMatch.job_id).where(
            JobMatch.status == "new",
            func.coalesce(JobMatch.triage, "").not_in(["apply", "skip", "closed", "maybe"]),
            func.length(func.trim(func.coalesce(Job.description, ""))) >= PROVISIONAL_MIN_CHARS,
        )
    ) or 0)


async def reading_is_throttled(db, row: SearchSettings | None) -> tuple[bool, int, int]:
    """Whether no posting page should be read now because enough work already waits, with the
    two counts behind the decision: the actionable demand and the undecided backlog. Reading
    stops when the actionable demand is met (so discovery keeps the prepare queue fed, not a
    pile of undecided matches) or when the undecided backlog reaches its cap (so it cannot run
    away)."""
    actionable = await actionable_waiting(db)
    undecided = await undecided_waiting(db)
    stop = actionable >= actionable_enough(row) or undecided >= undecided_cap(row)
    return stop, actionable, undecided


async def store_cards(
    source_id: int, jobs: list[RawJob], country: str = "", max_age_days: int | None = None
) -> tuple[int, int]:
    """Store the jobs of one search page and match the unseen ones.

    Returns (jobs on the page inside the age limit, new matches). Uses the monitor's store,
    so a job is one row whichever way it was found, and a job has one match. A new match may
    alert the owner once the shortlist says "apply". A match without a description gets its
    title rank.
    """
    if max_age_days is not None:
        cutoff = naive_utc_now() - timedelta(days=max_age_days)
        jobs = [
            j for j in jobs if j.posted_at is None or j.posted_at.replace(tzinfo=None) >= cutoff
        ]
    for job in jobs:
        if country and not job.country:
            job.country = country
    async with poller._write_lock(), AsyncSessionLocal() as db:
        source = await db.get(JobSource, source_id)
        if source is None:
            return 0, 0
        changed: list[Job] = []
        seen: list[Job] = []
        inserted = await upsert_discovered(db, source, jobs, changed=changed, seen=seen)
        filters = await poller._load_filters(db)
        matcher = await load_matcher(db)
        matches = await match_new(db, inserted, filters, 0.0, matcher)
        if changed:
            await rescore_all(db, matcher, filters, force=True, job_ids={j.id for j in changed})
            matches += await match_new(db, changed, filters, 0.0, matcher)
        matches += await match_new(db, seen, filters, 0.0, matcher)
        row = (await db.scalars(select(SearchSettings).limit(1))).first()
        criteria = (row.criteria if row else None) or {}
        by_id = {job.id: job for job in [*inserted, *changed, *seen]}
        for match in matches:
            match.criteria_hash = ALERT_PENDING
            if match.triage_model is None:
                # Found by a board's own search, whichever source stored it first: the title
                # gate judges it.
                match.triage_model = "title:"
            if match.provisional:
                match.pre_score = matcher.title_rank(
                    raw_to_details(by_id[match.job_id]), filters, criteria
                )
        source.last_scraped_at = naive_utc_now()
        await db.commit()
        return len(jobs), len(matches)


__all__ = ["PACED_SITES", "PacedSearch", "PlanStatus", "is_paced", "store_cards"]
