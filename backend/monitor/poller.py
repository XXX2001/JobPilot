"""Monitor poller: one scheduler tick polls the sources that are due.

No LLM or cookies in discovery; signed-in page reading needs explicit opt-in.
Poll state lives on the ``job_sources`` row; each source gets its own DB session
and transaction, so a failed poll rolls back as a whole and never touches stored jobs.
"""

from __future__ import annotations

import asyncio
import logging
import random
from collections.abc import Awaitable, Callable
from datetime import datetime, time, timedelta
from typing import TYPE_CHECKING

import httpx
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.browser.chrome import signed_in_site_enabled
from backend.config import settings
from backend.database import AsyncSessionLocal
from backend.matching.filters import JobFilters
from backend.matching.matcher import JobMatcher, load_matcher
from backend.matching.prefs import load_prefs
from backend.models.job import Job, JobMatch, JobSource
from backend.monitor.linkedin_detail import Detail, read_jobs
from backend.monitor.notify import notify_text
from backend.monitor.store import (
    ALERT_PENDING,
    Ingested,
    ingest,
    match_new,
    rescore_all,
    rescore_match,
    write_lock,
)
from backend.scraping import budget
from backend.scraping.deduplicator import is_aggregator
from backend.scraping.sources import ADAPTERS, SourceError
from backend.scraping.sources.base import Config
from backend.utils.time import naive_utc_now

if TYPE_CHECKING:
    from backend.scraping.readings import Readings

logger = logging.getLogger(__name__)

# A stored job without a match is scored again after a CV or settings change if it
# was stored within this many days; an older posting is most likely filled.
RESCORE_UNMATCHED_DAYS = 30

CLOSED_REASON = "The employer has closed this posting."
Alert = Callable[[str, str], Awaitable[object]]  # (title, body)

# Seconds between polls when ``poll_interval_s`` is NULL, by adapter.
DEFAULT_INTERVAL_S = {
    "greenhouse": 60,
    "smartrecruiters": 60,
    "ashby": 60,
    "lever": 60,
    "indeed": 420,
    "linkedin_guest": 300,
}
FALLBACK_INTERVAL_S = 300
MAX_BACKOFF = timedelta(hours=6)
DEFAULT_WINDOW_HOURS = 2  # the indeed adapter's default when nothing is configured
MAX_ERROR_CHARS = 500
# Adapters that ask for a time window: their seed can miss postings that a later,
# differently cut window returns. A board adapter returns the whole board, and its
# posted_at may be old for a posting that was only just (re)published.
WINDOWED_ADAPTERS = frozenset({"indeed", "linkedin_guest"})

_rng = random.Random()


def next_due(now: datetime, interval_s: float, fail_count: int, rng: random.Random) -> datetime:
    """When to poll next: jittered interval after a success, capped doubling after failures."""
    if fail_count <= 0:
        return now + timedelta(seconds=interval_s * rng.uniform(0.8, 1.2))
    # exponent capped so a long outage cannot overflow; 2**20 intervals is far past 6 h
    backoff = timedelta(seconds=interval_s * 2 ** min(fail_count, 20))
    return now + min(backoff, MAX_BACKOFF)


def _predates(posted_at: datetime | None, cutoff: datetime | None) -> bool:
    """Was the job posted before ``cutoff``? Unknown dates count as not."""
    if posted_at is None or cutoff is None:
        return False
    if posted_at.time() == time.min:  # a bare day (LinkedIn without "x minutes ago")
        return posted_at.date() < cutoff.date()
    return posted_at < cutoff


# The names that ``backend/applier/autopilot.py`` uses.
_write_lock = write_lock


async def _load_filters(db: AsyncSession) -> JobFilters:  # pyright: ignore[reportUnusedFunction]
    return (await load_prefs(db)).filters


async def rescore_stale(
    db: AsyncSession, *, force: bool = False, after_save: bool = True
) -> int:
    """Bring the stored matches up to the owner's current CV and search settings.

    Called at startup and after a CV or settings save. ``force`` for a save that may
    have changed the hard filters (see :func:`rescore_all`). Commits on ``db``.

    Recently stored jobs that have no match are scored too: one the old CV, keywords or
    filters left out may match now. Nobody is notified of those; they show in the queue.
    At startup (``after_save=False``) only when a stored score was stale: otherwise
    nothing changed while the server was down. Returns how many matches were rescored.
    """
    async with write_lock():
        matcher = await load_matcher(db)
        filters = (await load_prefs(db)).filters
        count = await rescore_all(db, matcher, filters, force=force)
        created: list[JobMatch] = []
        if after_save or count:
            # ponytail: about 2 ms per job, on the event loop. Record the swept basis
            # and skip jobs already scored on it if a save gets slow.
            unmatched = (
                await db.execute(
                    select(Job)
                    .outerjoin(JobMatch, JobMatch.job_id == Job.id)
                    .where(
                        JobMatch.id.is_(None),
                        Job.scraped_at >= naive_utc_now() - timedelta(days=RESCORE_UNMATCHED_DAYS),
                    )
                )
            ).scalars()
            created = await match_new(db, list(unmatched), filters, filters.min_score, matcher)
        await db.commit()
    if count or created:
        logger.info("Rescored %d stored match(es), matched %d stored job(s)", count, len(created))
    return count


async def poll_source(
    db: AsyncSession,
    source: JobSource,
    client: httpx.AsyncClient,
    alert: Alert,
) -> int:
    """Poll one source and mark new matches eligible for a later shortlist alert.

    Commits on ``db``. Never raises for a failed poll: the failure is stored as
    ``fail_count`` / ``last_error`` and the next poll is pushed back.
    """
    now = naive_utc_now()
    cfg = dict(source.config or {})
    adapter = str(cfg.get("adapter") or "")
    interval_s = source.poll_interval_s or DEFAULT_INTERVAL_S.get(adapter, FALLBACK_INTERVAL_S)
    if source.window_hours:
        cfg["window_hours"] = source.window_hours
    # First successful poll: every job in the window is unseen. Seed silently.
    seeding = source.last_scraped_at is None
    # ... and a windowed source keeps returning postings older than its seed
    # (LinkedIn pages, Indeed overflow): those are stored and matched, not pushed.
    seeded_at = source.first_polled_at if adapter in WINDOWED_ADAPTERS else None

    found = Ingested([], [])
    fresh: list[tuple[JobMatch, Job]] = []
    try:
        poll = ADAPTERS.get(adapter)
        if poll is None:
            raise SourceError("transient", f"unknown adapter {adapter!r}")
        result = await poll(client, cfg, source.etag, source.last_scraped_at)
        # The fetch above ran unlocked; the writes below hold the lock up to the commit.
        async with write_lock():
            if not result.not_modified:
                prefs = await load_prefs(db)
                found = await ingest(
                    db, source, result.jobs, prefs, await load_matcher(db),
                    floor=prefs.filters.min_score,
                )
                if not seeding:
                    fresh = [(m, j) for m, j in found.new if not _predates(j.posted_at, seeded_at)]
                for match, _job in fresh:
                    match.criteria_hash = ALERT_PENDING
                source.etag = result.etag
                if result.truncated:
                    _narrow(source, cfg)
            source.fail_count, source.last_error = 0, None
            source.last_scraped_at = now
            source.first_polled_at = source.first_polled_at or now
            source.next_poll_at = next_due(now, interval_s, 0, _rng)
            await db.commit()
    except Exception as exc:  # noqa: BLE001 - one source must never break the tick
        await db.rollback()
        await db.refresh(source)  # rollback expired it
        if await _failed_poll(db, source, exc, now, interval_s):
            # Anyone with the ntfy topic reads this: a source name can name an employer,
            # and the detail can hold its address. Both are in the log.
            body = "A job source stopped after an authentication error. Open JobPilot."
            await _safely(alert("Source disabled", body), "alert", source.name)
        return 0

    if adapter == "linkedin_guest":
        await _read_linkedin_pages(db, fresh, source.name)
    return len(found.matches)


def _narrow(source: JobSource, cfg: Config) -> None:
    """The window held more than one page: Indeed is asked for half as much next time."""
    if cfg["adapter"] == "indeed":
        # ponytail: never widened back; the adapter already widens to cover
        # downtime. Grow it on quiet polls if a halved window proves too small.
        window = int(cfg.get("window_hours") or DEFAULT_WINDOW_HOURS)
        source.window_hours = max(1, window // 2)
    else:
        logger.warning("monitor: source %s: result truncated, jobs may be missed", source.name)


async def _failed_poll(
    db: AsyncSession, source: JobSource, exc: Exception, now: datetime, interval_s: float
) -> bool:
    """Store the failure. Returns whether the source is now switched off: its key was refused,
    retrying cannot help, the owner has to act."""
    error = str(exc) if isinstance(exc, SourceError) else f"{type(exc).__name__}: {exc}"
    if not isinstance(exc, SourceError | httpx.HTTPError):
        logger.error("monitor: source %s failed unexpectedly", source.name, exc_info=exc)
    source.last_error = error[:MAX_ERROR_CHARS]
    disabled = isinstance(exc, SourceError) and exc.kind == "auth"
    until = exc.until if isinstance(exc, SourceError) else None
    if disabled:
        source.enabled = False
    elif until is not None and isinstance(exc, SourceError) and exc.kind == "waits":
        source.next_poll_at = until  # nothing was sent: no failure of this source
    else:
        source.fail_count = (source.fail_count or 0) + 1
        due = next_due(now, interval_s, source.fail_count, _rng)
        source.next_poll_at = max(due, until or due)  # the host can ask for a longer wait
    await db.commit()
    logger.warning("monitor: source %s: %s", source.name, error)
    return disabled


async def _read_linkedin_pages(
    db: AsyncSession, created: list[tuple[JobMatch, Job]], source_name: str
) -> None:
    """Read the matched LinkedIn cards in the owner's logged-in Chrome and rescore them.

    Clear alert eligibility when a page is closed or scores below the minimum.
    The shortlist sends alerts only after judging a full description.
    Without the Chrome (not running, logged out) the cards stay as they are.
    """
    if not settings.LINKEDIN_READER_ENABLED or not signed_in_site_enabled("linkedin"):
        return
    # After the site objected to a signed-in read, no reader opens it for a day
    # (backend/scraping/chrome_reader.py).
    stopped = await budget.waits(budget.signed_in_key("linkedin.com"))
    if stopped is not None and stopped.kind == "refused":
        return
    cards = [(m, j) for m, j in created if not (j.description or "").strip()]
    try:
        details = await read_jobs([j.url for _, j in cards])
    except Exception:
        logger.exception("monitor: reading LinkedIn pages failed for source %s", source_name)
        return
    async with write_lock():
        matcher = await load_matcher(db)
        filters = (await load_prefs(db)).filters
        for match, job in cards:
            if detail := details.get(job.url):
                # Another source may have updated the row while the pages were read.
                await db.refresh(job)
                _add_detail(match, job, detail, matcher, filters)
        await db.commit()


def _add_detail(
    match: JobMatch, job: Job, detail: Detail, matcher: JobMatcher, filters: JobFilters
) -> None:
    if is_aggregator(job.apply_url) or job.apply_url == job.url:
        job.apply_method = detail.apply_method
    if len(detail.description or "") > len(job.description or ""):
        job.description = detail.description
    if job.description:
        rescore_match(match, job, matcher, filters)
    if detail.apply_method == "closed":
        match.triage, match.triage_reason = "closed", CLOSED_REASON
    if detail.apply_method == "closed" or match.score < filters.min_score:
        match.criteria_hash = None


async def _safely(call: Awaitable[object], what: str, source_name: str) -> None:
    """A source alert that fails must not undo a committed poll."""
    try:
        await call
    except Exception:
        logger.exception("monitor: %s failed for source %s", what, source_name)


async def monitor_tick(reader: Readings) -> None:
    """Poll every enabled adapter source that is due, a few at a time. While jobs that were
    found before still wait for JobPilot, only a source that the owner just added is polled."""
    from backend.applier import autopilot
    from backend.scraping import jobs_left

    now = naive_utc_now()
    async with AsyncSessionLocal() as db:
        if (await autopilot.load(db)).stopped_since is not None:
            return  # The owner chose Off.
        rows = (
            await db.execute(
                select(JobSource.id, JobSource.config, JobSource.first_polled_at).where(
                    JobSource.enabled.is_(True),
                    or_(JobSource.next_poll_at.is_(None), JobSource.next_poll_at <= now),
                )
            )
        ).all()
    # Sources of the old batch path carry no adapter: they are not the monitor's.
    due = {sid: polled for sid, cfg, polled in rows if cfg and cfg.get("adapter")}
    if any(due.values()) and await jobs_left.count(reader):
        due = {sid: polled for sid, polled in due.items() if polled is None}
    if not due:
        return

    semaphore = asyncio.Semaphore(max(1, settings.MONITOR_MAX_CONCURRENCY))

    async def poll_one(source_id: int, client: httpx.AsyncClient) -> None:
        async with semaphore:
            try:
                async with AsyncSessionLocal() as db:
                    source = await db.get(JobSource, source_id)
                    if source is not None:
                        await poll_source(db, source, client, notify_text)
            except Exception:
                logger.exception("monitor: tick failed for source %d", source_id)

    async with httpx.AsyncClient(timeout=20) as client:
        await asyncio.gather(*(poll_one(sid, client) for sid in due))
