"""The first visit to a site that the owner added: find its jobs, and the way back to them.

It starts at the address the owner has, also a bare home page, and opens a few pages as a person
would: from the home page to the jobs, a search for one word of the owner, one posting. What it
learns is kept: the address of a search (``ways.py``) and how the pages are read
(``site_map.py``). Every later visit is made with that, without a model.

It is signed out. It follows only links that stand on the page, on the sites that the owner
agreed to: their own address, and another one after they said yes.
"""

from __future__ import annotations

import asyncio
import logging
import random
from dataclasses import dataclass, field

from playwright.async_api import BrowserContext

from backend.models.job import JobSource
from backend.models.schemas import RawJob
from backend.scraping import blocks, boards, budget, feeds, plain_browser, site_map, ways
from backend.scraping.chrome_reader import Gone, NoAnswer, Objection
from backend.scraping.known_sites import Query
from backend.scraping.plain_browser import LeadsAway, Shown, Typed
from backend.scraping.scrapling_fetcher import SiteBlocked
from backend.scraping.site_prompts import display_name
from backend.scraping.sources.ats import posting_ref
from backend.scraping.ways import (
    KEYWORD,
    PLACE,
    Asks,
    Feed,
    Learnt,
    NotLearnt,
    Pages,
    Visit,
    Way,
    name_of,
)
from backend.utils.time import naive_utc_now

logger = logging.getLogger(__name__)

MAX_PAGES = 6  # of one visit, besides the second look at a learnt address and one posting
PAUSE_S = (2.0, 5.0)  # between two pages of the visit


@dataclass(frozen=True)
class Visited:
    """How the visit ended, and the jobs of the search that it was made for."""

    visit: Visit
    jobs: list[RawJob] = field(default_factory=list[RawJob])


async def learn(source: JobSource, query: Query, hosts: list[str]) -> Visited:
    """Visit the site from the address that the owner gave. One grant of the request budget of
    each site that it opens, whatever the number of pages. *hosts*: where it may go. Raises
    ``budget.BudgetWait`` when a site may not be asked now."""
    start = source.url or ""
    if board := boards.site_of(start):
        return Visited(NotLearnt(why=f"{display_name(board)} is a job board: see Settings, Sites"))
    walk = _Walk(source, query, start, hosts)
    await walk.turn(start)
    note = "read"
    try:
        async with plain_browser.open_browser() as walk.context:
            visited = await walk.to_the_jobs()
            visited = await walk.one_posting(visited)
    except Objection as exc:
        await walk.refused(exc)
        hint = (". Its list of jobs may be open: add the site by that address"
                if exc.note == blocks.SIGN_IN_PAGE else "")
        visited = Visited(NotLearnt(why=f"The site refused the visit: {exc}{hint}"))
    except SiteBlocked as exc:
        visited = Visited(NotLearnt(why=f"The site refused the visit: {exc}"))
    except (NoAnswer, Gone) as exc:
        note, visited = "no answer", Visited(NotLearnt(why=f"The page did not load: {exc}"))
    except budget.BudgetWait:
        raise
    except Exception as exc:  # noqa: BLE001 - whatever a page did, the owner is told
        logger.warning("The first visit to %s failed", source.name, exc_info=True)
        note = "no answer"
        visited = Visited(NotLearnt(why=f"The visit failed: {type(exc).__name__}"))
    finally:
        await walk.settle(note)
    return visited


class _Walk:
    """One visit under way."""

    context: BrowserContext

    def __init__(self, source: JobSource, query: Query, start: str, hosts: list[str]) -> None:
        self.source, self.query, self.hosts = source, query, hosts
        self.company = name_of(source)
        self.url = start
        self.words: list[Typed] = []  # typed on the page at ``url``
        self.listed: Visited | None = None  # the list without a search, if nothing better comes
        self.pages = 0
        self.tickets: dict[str, budget.Ticket] = {}  # by site
        self.site = ""  # that was asked last
        self.list_url = ""  # of the page whose map was learnt
        self.map_before: object = None  # what was known of its host before
        self.link = ""  # to the jobs, where a search is tried first
        self.with_place: tuple[Shown, str] | None = None  # the search in a place, its template

    async def turn(self, url: str) -> budget.Ticket:
        """The grant of this site, asked for once."""
        self.site = budget.site_key(url)
        if self.site not in self.tickets:
            self.tickets[self.site] = await budget.reserve(url)
        return self.tickets[self.site]

    async def refused(self, objection: Objection) -> None:
        await budget.settle(
            self.tickets.pop(self.site), refused=True,
            retry_after=objection.retry_after, note=objection.note)

    async def settle(self, note: str) -> None:
        for ticket in self.tickets.values():
            await budget.settle(ticket, refused=False, note=note, answered=note == "read")

    def _may_open(self, url: str) -> bool:
        return plain_browser.on_sites(self.hosts, url)

    async def _open(self, url: str, words: list[Typed]) -> Shown:
        if self.pages:
            await asyncio.sleep(random.uniform(*PAUSE_S))
        self.pages += 1
        await self.turn(url)
        shown = await plain_browser.visit(self.context, url, words, self._may_open)
        await self.turn(shown.url)  # a redirect can lead to another site that the owner agreed to
        return shown

    def _end(self, why: str) -> Visited:
        return self.listed or Visited(NotLearnt(why=why))

    def _asks(self, url: str) -> Visited:
        if boards.site_of(url) or blocks.at(url):
            return self._end("The page does not lead to a list of jobs that can be read here")
        return Visited(Asks(address=url))

    def _learnt(self, way: Way, jobs: list[RawJob]) -> Visited:
        """The way in, unless the postings are on a site that the owner has to agree to first. A
        job board and a public interface have rules of their own."""
        for job in jobs:
            if not (self._may_open(job.url) or boards.site_of(job.url) or posting_ref(job.url)):
                return Visited(Asks(address=job.url))
        return Visited(Learnt(way=way, at=naive_utc_now()), jobs)

    async def to_the_jobs(self) -> Visited:
        while self.pages < MAX_PAGES:
            try:
                shown = await self._open(self.url, self.words)
            except LeadsAway as exc:
                return self._asks(exc.address)
            except NoAnswer:
                if not self.words:
                    raise
                if done := self._without_search("Its search box could not be used"):
                    return done
                continue
            if done := await self._look(shown):
                return done
        return self._end("The list of jobs was not found")

    async def _look(self, shown: Shown) -> Visited | None:
        """Find out what the page is. None: go on, to ``url`` with ``words``."""
        address, only = ways.learn(
            shown.url, self.query, typed_at=self.url if self.words else None)
        if len(self.words) == 2:
            # The same search without the place shows what else in the address belongs to it.
            self.words = self.words[:1]
            self.with_place = (shown, address) if PLACE in address else None
            return None
        if self.words and KEYWORD not in address:
            # The search cannot be made again from its address.
            return self._without_search(
                "The address after a search does not hold the words of the search")
        if self.with_place:
            (placed, other), self.with_place = self.with_place, None
            if ways.only_the_place_differs(other, address) and (
                    found := await self._read(placed, Pages(address=other), beside=shown)):
                return found
        return await self._read(shown, Pages(address=address, only=only))

    async def _read(
        self, shown: Shown, way: Pages, beside: Shown | None = None
    ) -> Visited | None:
        """Read the jobs of this page. ``beside``: the same search without the place, which is
        read next when this one shows no jobs."""
        if feed := await self._feed(shown, way, beside):
            return feed
        if self.words and self.list_url:
            jobs, _ = await site_map.read_cards(
                shown.html, shown.url, self.source.name, self.company)
            if jobs:
                return await self._tried(way, shown, jobs)
        if not self.list_url:
            self.map_before = site_map.known(shown.url)
        answer = await site_map.learn_first(
            shown.html, shown.url, self.source.name, self.company)
        if beside and not isinstance(answer, site_map.Listed | site_map.Wall):
            return None  # the site may not know the place in these words
        return await self._take(shown, way, answer)

    async def _tried(self, way: Pages, shown: Shown, jobs: list[RawJob]) -> Visited:
        """The way in, once its address was opened. A session and the like are left out of it, so
        it can differ from the address at which the jobs were shown."""
        again = way.at(self.query)
        if again != shown.url:
            try:
                page = await self._open(again, [])
            except (NoAnswer, Gone):
                return self._end("The address of a search does not work a second time")
            found, _ = await site_map.read_cards(
                page.html, page.url, self.source.name, self.company)
            if not found:
                return self._end("The address of a search does not show the jobs a second time")
        return self._learnt(way, jobs)

    async def _take(
        self, shown: Shown, way: Pages,
        answer: site_map.Listed | site_map.Leads | site_map.Empty | site_map.Wall
        | site_map.Nothing,
    ) -> Visited | None:
        """What the model saw. None: go on."""
        match answer:
            case site_map.Wall():
                raise Objection("a notice")
            case site_map.Empty():
                return (self._learnt(way, []) if KEYWORD in way.address
                        else self._end("The page says that there are no jobs"))
            case site_map.Nothing(why=why):
                return self._end(why)
            case site_map.Listed(jobs=jobs, boxes=boxes):
                self.list_url = shown.url
                found = await self._tried(way, shown, jobs)
                if KEYWORD in way.address or not boxes.keyword or isinstance(found.visit, Asks):
                    return found
                self.listed = found if isinstance(found.visit, Learnt) else None
                return self._search(shown, boxes)
            case site_map.Leads(address=link, boxes=boxes):
                if not boxes.keyword or self.words:
                    return self._follow(link)
                self.link = link
                return self._search(shown, boxes)

    def _search(self, shown: Shown, boxes: site_map.Boxes) -> None:
        self.url, self.words = shown.url, [Typed(boxes.keyword, self.query.keyword)]
        if boxes.place and self.query.place:
            self.words.append(Typed(boxes.place, self.query.place))

    def _without_search(self, why: str) -> Visited | None:
        """A search could not be made: go on with the link to the jobs, where there is one."""
        link, self.link = self.link, ""
        return self._follow(link) if link and not self.listed else self._end(why)

    def _follow(self, link: str) -> Visited | None:
        if not link:
            return self._end("The page does not lead to a list of jobs")
        if blocks.at(link) or not self._may_open(link):
            return self._asks(link)
        self.url, self.words = link, []
        return None

    async def _feed(self, shown: Shown, page: Pages, beside: Shown | None) -> Visited | None:
        """The feed of this search, where the page names one that can be trusted with it."""
        link = feeds.named(shown.html, shown.url)
        typed_at = self.url if self.words else None
        address, limit = ways.learn(link, self.query, typed_at) if link else ("", "")
        if KEYWORD not in address or (limit and not page.only):
            return None  # a feed of the whole site can be news; one of one place hides the others
        if beside and not ways.only_the_place_differs(address, ways.template(
                feeds.named(beside.html, beside.url), self.query, typed_at)):
            return None
        way = Feed(address=address, only=limit)
        link = way.at(self.query)
        await asyncio.sleep(random.uniform(*PAUSE_S))
        try:
            text = await feeds.fetch(link, await self.turn(link))
            jobs = await feeds.read(text, link, self.source.name, self.company)
        except SiteBlocked:
            del self.tickets[self.site]  # its refusal is on record already
            raise
        except Exception as exc:  # noqa: BLE001 - then the page itself is read
            logger.warning("The feed of %s was not read: %s", self.source.name, exc)
            return None
        return self._learnt(way, jobs) if feeds.newest_first(jobs) else None

    async def one_posting(self, visited: Visited) -> Visited:
        """Open one posting where the list brings no text, so that its map is learnt too, and
        because a menu ("About us", "Press") can look like a list of jobs. A posting that did not
        load proves nothing: then the addresses decide."""
        jobs = visited.jobs
        job = next((job for job in jobs if self._may_open(job.url)), None)
        if not jobs or jobs[0].description:
            return visited
        answer = await self._posting(job) if job else None
        real = isinstance(answer, str) or (
            site_map.like_postings(jobs) if answer is None else site_map.numbered(jobs))
        if real:
            return visited
        if self.list_url:
            site_map.put_back(self.list_url, self.map_before)
        return Visited(NotLearnt(why="What looked like a list of jobs holds no postings"))

    async def _posting(self, job: RawJob) -> str | site_map.Nothing | None:
        """Its text, which the job then has. None when it did not load."""
        try:
            shown = await self._open(job.url, [])
            answer = await site_map.posting_text(
                shown.html, job.url, self.source.name, job.title)
            if isinstance(answer, site_map.Wall):
                raise Objection("a notice")
        except Objection as exc:
            await self.refused(exc)
        except (NoAnswer, Gone, budget.BudgetWait) as exc:
            logger.warning("The first posting of %s did not load: %s", self.source.name, exc)
        else:
            if isinstance(answer, str):
                job.description = answer
            else:
                logger.warning(
                    "The first posting of %s was not read: %s", self.source.name, answer.why)
            return answer
        return None
