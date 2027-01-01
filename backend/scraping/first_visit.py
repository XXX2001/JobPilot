"""The first visit to a site that the owner added: find its jobs, and the way back to them.

It starts at the address the owner has, also a bare home page, and opens a few pages as a person
would: from the home page to the jobs, a search for one word of the owner, one posting. What it
learns is kept: the address of a search (``ways.py``) and how the pages are read
(``site_map.py``). Every later visit is made with that, without a model.

It is signed out. It follows only links that stand on the page, on the same site; at another
site it stops and asks the owner once.
"""

from __future__ import annotations

import asyncio
import logging
import random
from dataclasses import dataclass, field

from playwright.async_api import BrowserContext

from backend.models.job import JobSource
from backend.models.schemas import RawJob
from backend.scraping import blocks, boards, budget, feeds, plain_browser, site_map
from backend.scraping.chrome_reader import Gone, NoAnswer, Objection
from backend.scraping.known_sites import Query
from backend.scraping.plain_browser import Shown, Typed, same_site
from backend.scraping.scrapling_fetcher import SiteBlocked
from backend.scraping.site_prompts import display_name
from backend.scraping.ways import (
    KEYWORD,
    Asks,
    Feed,
    Learnt,
    NotLearnt,
    Pages,
    Visit,
    Way,
    name_of,
    template,
)
from backend.utils.time import naive_utc_now

logger = logging.getLogger(__name__)

MAX_PAGES = 6  # of one visit, the posting not counted
PAUSE_S = (2.0, 5.0)  # between two pages of the visit


@dataclass(frozen=True)
class Visited:
    """How the visit ended, and the jobs of the search that it was made for."""

    visit: Visit
    jobs: list[RawJob] = field(default_factory=list[RawJob])


def _learnt(way: Way, jobs: list[RawJob]) -> Visited:
    return Visited(Learnt(way=way, at=naive_utc_now()), jobs)


async def learn(source: JobSource, query: Query, start: str) -> Visited:
    """Visit the site from *start*. One grant of its request budget, whatever pages it opens.
    Raises ``budget.BudgetWait`` when the site may not be asked now."""
    if board := boards.site_of(start):
        return Visited(NotLearnt(why=f"{display_name(board)} is a job board: see Settings, Sites"))
    ticket = await budget.reserve(start)
    try:
        async with plain_browser.open_browser() as context:
            walk = _Walk(context, source, query, ticket, start)
            visited = await walk.to_the_jobs()
            await walk.one_posting(visited.jobs)
    except (Objection, SiteBlocked) as exc:
        if isinstance(exc, Objection):  # the refusal of a feed is on record already
            await budget.settle(
                ticket, refused=True, retry_after=exc.retry_after, note=exc.note)
        return Visited(NotLearnt(why=f"The site refused the visit: {exc}"))
    except Exception as exc:  # noqa: BLE001 - whatever a page did, the owner is told
        logger.warning("The first visit to %s failed", source.name, exc_info=True)
        await budget.settle(ticket, refused=False, note="no answer", answered=False)
        why = str(exc) if isinstance(exc, NoAnswer | Gone) else type(exc).__name__
        return Visited(NotLearnt(why=f"The page did not load: {why}"))
    await budget.settle(ticket, refused=False, note="read")
    return visited


class _Walk:
    """One visit under way."""

    def __init__(
        self, context: BrowserContext, source: JobSource, query: Query, ticket: budget.Ticket,
        start: str,
    ) -> None:
        self.context, self.source, self.query, self.ticket = context, source, query, ticket
        self.company = name_of(source)
        self.start = self.url = start
        self.words: list[Typed] = []  # typed on the page at ``url``
        self.listed: Visited | None = None  # the list without a search, if nothing better comes
        self.pages = 0

    async def _open(self, url: str, words: list[Typed]) -> Shown:
        if self.pages:
            await asyncio.sleep(random.uniform(*PAUSE_S))
        self.pages += 1
        return await plain_browser.visit(self.context, url, words)

    def _end(self, why: str) -> Visited:
        return self.listed or Visited(NotLearnt(why=why))

    async def to_the_jobs(self) -> Visited:
        while self.pages < MAX_PAGES:
            try:
                shown = await self._open(self.url, self.words)
            except NoAnswer:
                if not self.words:
                    raise
                return self._end("Its search box could not be used")
            if done := await self._look(shown):
                return done
        return self._end("The list of jobs was not found")

    async def _look(self, shown: Shown) -> Visited | None:
        """Find out what the page is. None: go on, to ``url`` with ``words``."""
        address = template(shown.url, self.query)
        if self.words and KEYWORD not in address:
            # The address says nothing about the search, so it cannot be made again.
            return self._end("The address of the site does not change with a search")
        if feed := await self._feed(shown):
            return feed
        if self.words and self.listed:
            jobs, _ = site_map.read_cards(shown.html, shown.url, self.source.name, self.company)
            if jobs:
                return _learnt(Pages(address=address), jobs)
        return self._take(shown, address, await site_map.learn_first(
            shown.html, shown.url, self.source.name, self.company))

    def _take(
        self, shown: Shown, address: str,
        answer: site_map.Listed | site_map.Leads | site_map.Empty | site_map.Wall
        | site_map.Nothing,
    ) -> Visited | None:
        """What the model saw. None: go on."""
        match answer:
            case site_map.Wall():
                raise Objection("a notice")
            case site_map.Empty() | site_map.Nothing() if len(self.words) == 2:
                self.words = self.words[:1]  # the site may not know the place in these words
                return None
            case site_map.Empty():
                return (_learnt(Pages(address=address), []) if KEYWORD in address
                        else self._end("The page says that there are no jobs"))
            case site_map.Nothing(why=why):
                return self._end(why)
            case site_map.Listed(jobs=jobs, boxes=boxes):
                found = _learnt(Pages(address=address), jobs)
                if KEYWORD in address or not boxes.keyword:
                    return found
                self.listed = found
                return self._search(shown, boxes)
            case site_map.Leads(address=link, boxes=boxes):
                return (self._search(shown, boxes) if boxes.keyword and not self.words
                        else self._follow(shown, link))

    def _search(self, shown: Shown, boxes: site_map.Boxes) -> None:
        self.url, self.words = shown.url, [Typed(boxes.keyword, self.query.keyword)]
        if boxes.place and self.query.place:
            self.words.append(Typed(boxes.place, self.query.place))

    def _follow(self, shown: Shown, link: str) -> Visited | None:
        if not link or boards.site_of(link) or blocks.at(link):
            return self._end("The page does not lead to a list of jobs that can be read here")
        if not same_site(shown.url, link):
            return Visited(Asks(address=link))
        self.url, self.words = link, []
        return None

    async def _feed(self, shown: Shown) -> Visited | None:
        """The feed of this search, where the page names one that can be trusted with it."""
        link = feeds.named(shown.html, shown.url)
        address = template(link, self.query) if link else ""
        if KEYWORD not in address:
            return None  # a feed of the whole site can be news
        await asyncio.sleep(random.uniform(*PAUSE_S))
        try:
            text = await feeds.fetch(link, self.ticket)
            jobs = feeds.read(text, link, self.source.name, self.company)
        except SiteBlocked:
            raise
        except Exception as exc:  # noqa: BLE001 - then the page itself is read
            logger.warning("The feed of %s was not read: %s", self.source.name, exc)
            return None
        return _learnt(Feed(address=address), jobs) if feeds.newest_first(jobs) else None

    async def one_posting(self, jobs: list[RawJob]) -> None:
        """Open one posting where the list brings no text, so that its map is learnt too. A
        posting that is not read changes nothing: it is tried again when it is its turn."""
        job = next(iter(jobs), None)
        if job is None or job.description or not same_site(self.start, job.url):
            return
        try:
            shown = await self._open(job.url, [])
        except (NoAnswer, Gone) as exc:
            logger.warning("The first posting of %s did not load: %s", self.source.name, exc)
            return
        answer = await site_map.posting_text(shown.html, job.url, self.source.name, job.title)
        match answer:
            case site_map.Wall():
                raise Objection("a notice")
            case site_map.Nothing(why=why):
                logger.warning("The first posting of %s was not read: %s", self.source.name, why)
            case str():
                job.description = answer
