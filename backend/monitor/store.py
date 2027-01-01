"""Monitor store: one row per job, one match per job (spec D2, D3).

Neither function commits — the caller (the poller, one session per source)
owns the transaction so a failed poll rolls back as a whole.
"""
from __future__ import annotations

import asyncio
import logging
import weakref
from dataclasses import dataclass, field
from datetime import timedelta

from sqlalchemy import select, update
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.ext.asyncio import AsyncSession

from backend.matching.filters import JobFilters
from backend.matching.matcher import JobMatcher, load_matcher
from backend.matching.prefs import SearchPrefs
from backend.matching.scorer import PROVISIONAL_MIN_CHARS, ScoreResult
from backend.models.job import Job, JobMatch, JobSource
from backend.models.schemas import JobDetails, RawJob
from backend.scraping.deduplicator import better_link, dedup_key
from backend.scraping.details import DETAIL_ADAPTERS, posting_ref
from backend.utils.time import naive_utc_now

logger = logging.getLogger(__name__)

# ``JobMatch.criteria_hash`` of a match that may still alert the owner. It survives title-only
# cards until the shortlist can judge the full text.
ALERT_PENDING = "alert"
_REOPENED_AFTER = timedelta(hours=12)
_NOT_JUDGED = dict(triage=None, triage_reason=None, triage_quote=None, triage_missing=None,
                   triage_model=None, triaged_at=None)


async def _judge_again(
    db: AsyncSession, job: Job, *, reposted: bool = False, closed_only: bool = False
) -> None:
    """Let the shortlist judge a posting that changed since its verdict.

    ``criteria_hash`` stays, so an alert that was sent is not sent twice. A posting closed under
    its old ID and online again under a new one is a new job: it may alert.
    """
    match = JobMatch.job_id == job.id, JobMatch.status == "new"
    if reposted:
        await db.execute(update(JobMatch).where(*match, JobMatch.triage == "closed").values(
            **_NOT_JUDGED, criteria_hash=ALERT_PENDING, matched_at=naive_utc_now()))
    if closed_only:
        return
    await db.execute(update(JobMatch).where(
        *match, JobMatch.triage.is_not(None), JobMatch.triage != "closed").values(**_NOT_JUDGED))


def raw_to_details(raw: RawJob | Job) -> JobDetails:
    """Convert a ``RawJob`` — or a stored ``Job`` row — to ``JobDetails`` for matching."""
    return JobDetails(
        id=raw.id if isinstance(raw, Job) else None,
        title=raw.title,
        company=raw.company,
        location=raw.location or "",
        country=raw.country or "",
        description=raw.description or "",
        salary_min=raw.salary_min,
        salary_max=raw.salary_max,
        url=raw.url or "",
        apply_url=raw.apply_url or "",
        apply_method=raw.apply_method or "",
        posted_at=raw.posted_at,
    )


# One per event loop: an asyncio.Lock binds to the loop it first waits on.
_write_locks: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = (
    weakref.WeakKeyDictionary()
)


def write_lock() -> asyncio.Lock:
    """Serialises the writers of jobs and matches, so they do not wait on SQLite's lock.

    ponytail: one lock for every source. SQLite has a single writer anyway; split it only if
    the store moves to a database with row locks.
    """
    return _write_locks.setdefault(asyncio.get_running_loop(), asyncio.Lock())


@dataclass
class Discovered:
    """The rows one source's jobs landed on, each row once per list."""

    inserted: list[Job] = field(default_factory=list[Job])
    changed: list[Job] = field(default_factory=list[Job])  # known: title, place or text changed
    seen: list[Job] = field(default_factory=list[Job])  # known, changed or not


@dataclass(frozen=True)
class _Source:
    """What the store has to know about the source of the jobs."""

    row: JobSource
    listed: set[str]  # the IDs in this answer
    own_details: bool  # the shortlist reads this source's postings itself
    readable: set[int]  # the sources for which that holds


async def _by_hash(db: AsyncSession, key: str) -> Job | None:
    return (await db.scalars(select(Job).where(Job.dedup_hash == key))).one_or_none()


async def _find(db: AsyncSession, source: JobSource, raw: RawJob, key: str) -> Job | None:
    """The row of this posting: by the source's own ID first, then by the dedup hash."""
    if raw.external_id:
        own = (await db.scalars(select(Job).where(
            Job.source_id == source.id, Job.external_id == raw.external_id))).one_or_none()
        if own is not None:
            return own
    return await _by_hash(db, key)


async def _insert(db: AsyncSession, source: JobSource, raw: RawJob, key: str) -> Job | None:
    """The new row, or None when another session stored this hash since the lookup.

    Not a SAVEPOINT: pysqlite opens no transaction before one, so its RELEASE would commit the
    job ahead of its match.
    """
    now = naive_utc_now()
    return await db.scalar(
        insert(Job)
        .values(
            source_id=source.id,
            external_id=raw.external_id or None,
            title=raw.title,
            company=raw.company,
            location=raw.location,
            country=raw.country,
            salary_text=raw.salary_text or None,
            salary_min=raw.salary_min,
            salary_max=raw.salary_max,
            description=raw.description,
            url=raw.url,
            apply_url=raw.apply_url or raw.url,
            apply_method=raw.apply_method,
            posted_at=raw.posted_at,
            dedup_hash=key,
            raw_data=raw.raw_data,
            first_seen_at=now,
            last_seen_at=now,
        )
        .on_conflict_do_nothing(index_elements=["dedup_hash"])
        .returning(Job)
    )


async def _follow_new_id(db: AsyncSession, source: _Source, job: Job, raw: RawJob) -> None:
    """The same source carries this job under another ID: published again, or one of two
    identical openings. Follow the one that is online; the old ID now reads "closed"."""
    logger.info(
        "source %s: posting %r merged into job %d (%r): same company/title/location",
        source.row.name, raw.external_id, job.id, job.external_id,
    )
    if job.external_id not in source.listed:
        job.external_id, job.url = raw.external_id, raw.url
        job.apply_url = raw.apply_url or raw.url
        # A search window shows two such postings in turn: no new verdict each time.
        await _judge_again(db, job, reposted=True, closed_only=not source.own_details)


async def _refresh(db: AsyncSession, source: _Source, job: Job, raw: RawJob) -> bool:
    """Bring a known row up to date with this sighting. Returns whether its text grew."""
    now = naive_utc_now()
    same_posting = job.source_id == source.row.id and job.external_id == raw.external_id
    if (source.own_details and same_posting
            and job.last_seen_at and now - job.last_seen_at > _REOPENED_AFTER):
        # Listed again under the same ID after an absence. Without the absence, a list that
        # lags behind its own detail page would reopen it at every poll.
        await _judge_again(db, job, reposted=True, closed_only=True)
    job.last_seen_at = now
    grew = len(raw.description) > len(job.description or "")
    if grew:
        job.description = raw.description
        if job.source_id not in source.readable and not posting_ref(job.apply_url):
            # Otherwise the shortlist already read the posting itself.
            await _judge_again(db, job)
    if better_link(job.apply_url, raw.apply_url, raw.source_name):
        job.apply_method = raw.apply_method or ("external" if job.apply_url else job.apply_method)
        readable = posting_ref(job.apply_url)
        job.apply_url = raw.apply_url
        if posting_ref(raw.apply_url) and not readable:
            await _judge_again(db, job)  # Its full text can be read now.
    return grew


async def upsert_discovered(
    db: AsyncSession, source: JobSource, jobs: list[RawJob]
) -> Discovered:
    """Store unseen jobs and bring the known ones up to date.

    Identity is ``(source.id, external_id)`` first, then ``dedup_hash`` — so the same posting
    seen on a second source refreshes the first row instead of creating another. A posting
    found by its ID that was retitled gets the new title and hash, so the second source still
    lands on it.

    Known miss (accepted): ``jobs.dedup_hash`` is globally unique, so the hash fallback also
    merges two postings of *one* source that carry different IDs but the same
    company/title/city — a repost, or two identical openings. The second is not stored; it is
    logged. Telling them apart needs a source-qualified hash column.
    """
    readable = {
        sid for sid, config in await db.execute(select(JobSource.id, JobSource.config))
        if (config or {}).get("adapter") in DETAIL_ADAPTERS
    }
    about = _Source(source, {raw.external_id for raw in jobs}, source.id in readable, readable)
    inserted: dict[int, Job] = {}
    changed: dict[int, Job] = {}
    seen: dict[int, Job] = {}
    for raw in jobs:
        key = dedup_key(raw.company, raw.title, raw.location)
        job = await _find(db, source, raw, key)
        if job is None:
            job = await _insert(db, source, raw, key)
            if job is not None:
                inserted[job.id] = job
                continue
            job = await _by_hash(db, key)  # two sources met in one tick: the other one won
            assert job is not None
        retitled = False
        if job.dedup_hash != key:  # found by its ID, under another title
            twin = await _by_hash(db, key)
            if twin is not None:
                seen[twin.id] = twin  # another row already owns the new hash
            else:
                job.title, job.company, job.location = raw.title, raw.company, raw.location
                job.dedup_hash, retitled = key, True
                await _judge_again(db, job)
        elif (raw.external_id and job.source_id == source.id and job.external_id
                and job.external_id != raw.external_id):
            await _follow_new_id(db, about, job, raw)
        seen[job.id] = job
        if await _refresh(db, about, job, raw) or retitled:
            changed[job.id] = job
    known = [{i: j for i, j in rows.items() if i not in inserted} for rows in (changed, seen)]
    return Discovered(list(inserted.values()), *(list(rows.values()) for rows in known))


@dataclass(frozen=True)
class Ingested:
    """The matches that one answer of a source led to, each with its job."""

    new: list[tuple[JobMatch, Job]]  # of jobs nobody had stored before
    known: list[tuple[JobMatch, Job]]  # of jobs that were stored without a match

    @property
    def matches(self) -> list[tuple[JobMatch, Job]]:
        return self.new + self.known


async def ingest(
    db: AsyncSession, source: JobSource, jobs: list[RawJob], prefs: SearchPrefs,
    matcher: JobMatcher, *, floor: float, all_known: bool = False,
) -> Ingested:
    """Store the jobs a source returned, score the ones that changed and match them.

    ``all_known``: also match known jobs that did not change, for a search whose ``floor`` is
    lower than that of the source that stored them first.
    """
    filters = prefs.filters
    found = await upsert_discovered(db, source, jobs)
    new = await match_new(db, found.inserted, filters, floor, matcher)
    if found.changed:
        await rescore_all(db, matcher, filters, force=True, job_ids={j.id for j in found.changed})
    known = await match_new(
        db, found.seen if all_known else found.changed, filters, floor, matcher)
    by_id = {job.id: job for job in [*found.inserted, *found.seen]}
    return Ingested([(m, by_id[m.job_id]) for m in new], [(m, by_id[m.job_id]) for m in known])


async def match_new(
    db: AsyncSession,
    jobs: list[Job],
    filters: JobFilters,
    min_score: float,
    matcher: JobMatcher | None = None,
) -> list[JobMatch]:
    """Create one ``new`` match per job scoring ``>= min_score`` (``0`` for a browser source)
    that has no match at all.

    A job a hard filter rejects is never matched, whatever the threshold. ``matcher``
    defaults to the owner's (:func:`load_matcher`).
    """
    if not jobs:
        return []
    trusted = set(await db.scalars(select(JobSource.id).where(JobSource.type == "browser")))
    matcher = matcher or await load_matcher(db)
    matched_ids = set(
        (
            await db.execute(
                select(JobMatch.job_id).where(JobMatch.job_id.in_({j.id for j in jobs}))
            )
        ).scalars()
    )
    # A company's tracking boards carry the same posting under other company names
    # ("LinkedIn Job Wrapping"), which the dedup hash cannot merge: one match per repost.
    # ponytail: exact description equality; compare a normalised text if reposts differ.
    described = {j.description for j in jobs if repost_key(j)}
    reposted = {
        repost_key(j)
        for j in (
            await db.execute(
                select(Job)
                .join(JobMatch, JobMatch.job_id == Job.id)
                .where(Job.description.in_(described))
            )
        ).scalars()
    }
    today = naive_utc_now().date()
    created: list[JobMatch] = []
    for job in jobs:
        key = repost_key(job)
        if job.id in matched_ids or (key and key in reposted):
            continue
        result = matcher.explain(raw_to_details(job), filters)
        floor = 0.0 if job.source_id in trusted else min_score
        if not result.passed_filters or result.score < floor:
            continue
        matched_ids.add(job.id)
        reposted.add(key)
        match = JobMatch(job_id=job.id, batch_date=today, status="new")
        _write_score(match, result, matcher)
        db.add(match)
        created.append(match)
    await db.flush()
    return created


def repost_key(job: Job) -> tuple[str, str, str] | None:
    """Same title, city and description = the same posting. None for a bare card."""
    description = job.description or ""
    if len(description) < PROVISIONAL_MIN_CHARS:
        return None
    city = (job.location or "").split(",")[0]
    return (job.title or "").strip().lower(), city.strip().lower(), description


def _write_score(match: JobMatch, result: ScoreResult, matcher: JobMatcher) -> None:
    match.score = result.score
    # The posting's skills the CV covers, fully or by family.
    match.keyword_hits = dict.fromkeys(result.covered + result.partial, True)
    match.score_basis = matcher.score_basis
    match.provisional = result.provisional
    match.location_unverified = result.location_unverified


def rescore_match(
    match: JobMatch, job: Job, matcher: JobMatcher, filters: JobFilters
) -> ScoreResult:
    """Score a match again on the job's text as it is now."""
    result = matcher.explain(raw_to_details(job), filters)
    _write_score(match, result, matcher)
    return result


async def rescore_all(
    db: AsyncSession, matcher: JobMatcher, filters: JobFilters, *, force: bool = False,
    job_ids: set[int] | None = None,
) -> int:
    """Recompute the ``new`` matches scored on another CV, keywords or gazetteer.

    ``score_basis`` does not cover the hard filters (locations, exclusions, remote
    only): ``force`` rescores every ``new`` match, for the caller that just changed them.

    ``job_ids`` limits the sweep when only some postings changed.
    Returns how many were rescored. A match the filters now reject stays, at 0.
    """
    query = select(JobMatch, Job).join(Job, Job.id == JobMatch.job_id).where(
        JobMatch.status == "new"
    )
    if job_ids is not None:
        query = query.where(Job.id.in_(job_ids))
    if not force:
        query = query.where(JobMatch.score_basis.is_distinct_from(matcher.score_basis))
    rows = (await db.execute(query)).all()
    for match, job in rows:
        rescore_match(match, job, matcher, filters)
    await db.flush()
    return len(rows)
