"""Which posting is read next, how it is read, and what becomes of its text.

A board's search gives cards without a description. A posting page is read in the signed-in
JobPilot Chrome where the owner allowed that for the site, and only there; for the other sites
it is a signed-out request inside the site's budget.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from sqlalchemy import Select, and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.applier import autopilot
from backend.config import settings
from backend.database import AsyncSessionLocal
from backend.matching.matcher import load_matcher
from backend.matching.prefs import SearchPrefs, load_prefs
from backend.matching.prescore import title_fails
from backend.matching.scorer import PROVISIONAL_MIN_CHARS
from backend.models.job import Job, JobMatch, JobSource
from backend.monitor.store import raw_to_details, rescore_match, write_lock
from backend.scraping import boards, budget, plain_browser, site_map
from backend.scraping.boards import MemberPosting
from backend.scraping.chrome_reader import ChromePostings, NotOpened, Silent, Stopped, Unread
from backend.scraping.deduplicator import is_aggregator
from backend.scraping.scrapling_fetcher import ScraplingFetcher, SiteBlocked
from backend.scraping.sources.ats import ATS_BOARDS, posting_ref
from backend.scraping.ways import Learnt, visit_of
from backend.security.sanitizer import sanitize_url
from backend.utils.time import naive_utc_now

logger = logging.getLogger(__name__)

TRIES = 2  # per match
RETRY_AFTER = timedelta(hours=6)
_CANDIDATE_LIMIT = 2000
# The described jobs that nobody judged yet may grow to this many days of applications before
# reading stops: an ordinary backlog never does, and reading cannot run away.
_UNDECIDED_DAYS = 10
_READY_DAYS = 3
# A title that the title gate has not judged is not opened before the gate had this time for it:
# of the titles that it leaves out, none deserves a page.
_GATE_TIME = timedelta(minutes=30)
_TEXT_LENGTH = func.length(func.trim(func.coalesce(Job.description, "")))


@dataclass(frozen=True)
class Demand:
    """The work that already waits for the owner."""

    ready: int  # matches that the prepare queue can act on
    undecided: int  # described matches without a verdict; "maybe" is one
    daily_limit: int

    @property
    def why_enough(self) -> str:
        """Why no posting needs to be read now, or ""."""
        if self.ready >= _READY_DAYS * self.daily_limit:
            return f"{self.ready} jobs are ready to apply"
        if self.undecided >= _UNDECIDED_DAYS * self.daily_limit:
            return f"{self.undecided} undecided jobs wait for you"
        return ""


async def demand(db: AsyncSession, prefs: SearchPrefs) -> Demand:
    ready, _maybe = await autopilot.left_to_pick(db)
    undecided = await db.scalar(
        select(func.count()).select_from(JobMatch).join(Job, Job.id == JobMatch.job_id).where(
            JobMatch.status == "new",
            func.coalesce(JobMatch.triage, "").not_in(["apply", "skip", "closed", "maybe"]),
            _TEXT_LENGTH >= PROVISIONAL_MIN_CHARS,
        ))
    return Demand(ready, undecided or 0, prefs.daily_limit)


@dataclass(frozen=True)
class Reading:
    """The posting of one match, read next on its site."""

    match_id: int
    title: str
    url: str
    in_chrome: bool


def _approved(match: JobMatch) -> bool:
    """The title gate judged this title and let it through."""
    return match.triage == "title_only" and (match.triage_model or "").removeprefix(
        "title:") not in ("", match.triage_model)


def _waits_for_the_gate(match: JobMatch) -> bool:
    return match.triage_model == "title:" and match.matched_at > naive_utc_now() - _GATE_TIME


def _unread() -> Select[tuple[JobMatch, Job, dict[str, Any] | None]]:
    """New matches without a usable description that may be tried (again), the best first."""
    again = naive_utc_now() - RETRY_AFTER
    return (
        select(JobMatch, Job, JobSource.config)
        .join(Job, Job.id == JobMatch.job_id)
        .outerjoin(JobSource, JobSource.id == Job.source_id)
        .where(
            JobMatch.status == "new",
            func.coalesce(JobMatch.triage, "").not_in(["closed", "skip"]),
            _TEXT_LENGTH < PROVISIONAL_MIN_CHARS,
            JobMatch.enrich_tries < TRIES,
            JobMatch.enriched_at.is_(None) | (JobMatch.enriched_at < again),
        )
        .order_by(
            and_(JobMatch.triage == "title_only",
                 func.coalesce(JobMatch.triage_model, "").like("title:_%")).desc(),
            JobMatch.pre_score.is_(None), JobMatch.pre_score.desc(), JobMatch.id.desc(),
        )
        .limit(_CANDIDATE_LIMIT)
    )


class Readings:
    """Chooses, reads and stores posting texts."""

    def __init__(self, fetcher: ScraplingFetcher, chrome: ChromePostings) -> None:
        self.fetcher = fetcher
        self.chrome = chrome

    async def candidates(
        self, db: AsyncSession, prefs: SearchPrefs
    ) -> dict[str, list[tuple[JobMatch, Job]]]:
        """Per site, the matches whose posting page can be read: not one whose title already
        breaks a criterion, nor one that the shortlist reads from a public endpoint."""
        by_site: dict[str, list[tuple[JobMatch, Job]]] = {}
        for match, job, config in await db.execute(_unread()):
            url = sanitize_url(job.url or "")
            public = posting_ref(job.apply_url) or posting_ref(url) or (
                job.external_id and config and config.get("adapter") in ATS_BOARDS)
            if not url or public or not self._opens(url, config) or title_fails(
                    job.title or "", prefs.criteria):
                continue
            by_site.setdefault(budget.site_key(url), []).append((match, job))
        return by_site

    def _opens(self, url: str, config: dict[str, Any] | None) -> bool:
        """Whether JobPilot has a way to this posting: the JobPilot Chrome where the owner allowed
        it, else a signed-out request to a board whose pages are read in code, or a visit to a
        site of the owner whose first visit is made, on the hosts that they agreed to."""
        if self.chrome.allowed(url):
            return boards.posting_address(url) is not None
        if boards.site_of(url) is None:
            return isinstance(visit_of(config), Learnt) and (
                plain_browser.on_sites((config or {}).get("hosts") or [], url)
                and not site_map.unreadable_postings(url))
        return boards.site_of(url) in boards.READ_IN_CODE

    async def next(self, kept_for_searches: dict[str, int]) -> dict[str, Reading]:
        """Per site, the posting to read now: approved titles first, then the best title rank,
        then the newest. ``kept_for_searches``: per board, how many of the day's signed-in pages
        the searches still need."""
        chosen: dict[str, Reading] = {}
        async with AsyncSessionLocal() as db:
            prefs = await load_prefs(db)
            if (await demand(db, prefs)).why_enough:
                return {}
            for site, waiting in (await self.candidates(db, prefs)).items():
                pairs = [pair for pair in waiting if not _waits_for_the_gate(pair[0])]
                if not pairs:
                    continue
                address = f"https://{site}/"
                in_chrome = self.chrome.allowed(address)
                kept = kept_for_searches.get(boards.site_of(address) or "", 0)
                if not await self._open_now(site, in_chrome, kept):
                    continue
                matcher = await load_matcher(db)
                for match, job in pairs:
                    match.pre_score = matcher.title_rank(
                        raw_to_details(job), prefs.filters, prefs.criteria)
                match, job = max(pairs, key=lambda pair: (
                    _approved(pair[0]), pair[0].pre_score or 0.0, pair[0].id))
                chosen[site] = Reading(
                    match.id, job.title[:60], sanitize_url(job.url or ""), in_chrome)
            if chosen:
                async with write_lock():
                    await db.commit()  # the ranks, for the queue's order
        return chosen

    async def _open_now(self, site: str, in_chrome: bool, kept: int) -> bool:
        if not in_chrome:
            return await budget.enriched_today() < settings.ENRICH_DAILY_MAX and (
                await budget.waits(site) is None)
        if await self.chrome.hold(f"https://{site}/") is not None:
            return False
        row = (await budget.snapshot()).get(budget.signed_in_key(site))
        used = row.day_count if row and row.day == naive_utc_now().date() else 0
        return not kept or used + kept < settings.CHROME_READ_DAILY

    async def read(self, reading: Reading) -> str:
        """Read one posting and store its text. Returns what happened, for the owner, or ""."""
        if reading.in_chrome:
            return await self._read_in_chrome(reading)
        board = boards.site_of(reading.url)
        try:
            html = await (
                self.fetcher.fetch_page(reading.url, site=board, kind="enrich") if board
                else plain_browser.fetch_page(reading.url, kind="enrich"))
        except budget.BudgetWait:
            raise
        except SiteBlocked as exc:  # not a try of this posting: the budget holds the site back
            return f"A posting page was refused: {exc}"
        except Exception as exc:  # noqa: BLE001 - no answer: not a try, but others go first
            logger.warning("Posting page not fetched: %s", type(exc).__name__)
            await save(reading.match_id, tried=False)
            return ""
        try:
            text = await (self.fetcher.read_posting(html, board) if board
                          else self._read_added_site(html, reading))
        except SiteBlocked as exc:
            return f"A posting page was refused: {exc}"
        except Exception as exc:  # noqa: BLE001 - a page that cannot be read stays title-only
            logger.warning("Posting page not read: %s", type(exc).__name__)
            text = ""
        stored = await save(reading.match_id, text)
        return f"Description read: {reading.title}" if stored else ""

    @staticmethod
    async def _read_added_site(html: str, reading: Reading) -> str:
        """The text of a posting on a site of the owner, or ""."""
        match await site_map.posting_text(html, reading.url, "", reading.title):
            case str() as text:
                return text
            case site_map.Wall():
                raise await plain_browser.objected(reading.url, "enrich")
            case site_map.Nothing():
                return ""

    async def _read_in_chrome(self, reading: Reading) -> str:
        match await self.chrome.read(reading.url, reading.title):
            case MemberPosting(text=text, apply_method=how):
                if await save(reading.match_id, text, apply_method=how):
                    return f"Description read in the JobPilot Chrome: {reading.title}"
            case Unread():
                await save(reading.match_id)
            case Silent(tried=tried):
                await save(reading.match_id, tried=tried)
            case Stopped(note=note, tried=tried):
                if tried:
                    await save(reading.match_id)
                return f"The site showed {note} in the JobPilot Chrome"
            case NotOpened():
                pass
        return ""


async def save(
    match_id: int, text: str = "", *, tried: bool = True, apply_method: str = "",
    asked: bool = False,
) -> bool:
    """Count the attempt; store a text that is longer than the known one and score the match on
    it. Returns whether it was stored.

    ``tried=False``: the site gave no answer. The posting is asked for again after the usual
    delay, behind the others, and this was none of its tries. ``apply_method``: what the page
    says about how to apply, kept only where nothing is known yet. ``asked``: by the owner, who
    can want a shorter text in the place of a wrong one.
    """
    async with write_lock(), AsyncSessionLocal() as db:
        match = await db.get(JobMatch, match_id)
        job = await db.get(Job, match.job_id) if match else None
        if match is None or job is None:
            return False
        match.enrich_tries += tried
        boards_own_link = not job.apply_url or job.apply_url == job.url or is_aggregator(
            job.apply_url)
        if apply_method and boards_own_link and (job.apply_method or "unknown") == "unknown":
            job.apply_method = apply_method
        text = text.strip()
        known = len(job.description or "")
        stored = len(text) > 50 if asked else len(text) >= max(PROVISIONAL_MIN_CHARS, known + 1)
        if stored or not asked:
            match.enriched_at = naive_utc_now()
        if stored:
            job.description = text
            rescore_match(match, job, await load_matcher(db), (await load_prefs(db)).filters)
        await db.commit()
        return stored
