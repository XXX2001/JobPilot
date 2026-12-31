"""Monitor store: one row per job, one match per job (spec D2, D3).

Neither function commits — the caller (the poller, one session per source)
owns the transaction so a failed poll rolls back as a whole.
"""
from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.ext.asyncio import AsyncSession

from backend.matching.filters import JobFilters
from backend.matching.matcher import JobMatcher, load_matcher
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


def raw_to_details(raw: Any) -> JobDetails:
    """Convert a ``RawJob`` — or a stored ``Job`` row — to ``JobDetails`` for matching."""
    return JobDetails(
        title=raw.title,
        company=raw.company,
        location=getattr(raw, "location", "") or "",
        country=getattr(raw, "country", "") or "",
        description=getattr(raw, "description", "") or "",
        salary_min=getattr(raw, "salary_min", None),
        salary_max=getattr(raw, "salary_max", None),
        url=getattr(raw, "url", "") or "",
        apply_url=getattr(raw, "apply_url", "") or "",
        apply_method=getattr(raw, "apply_method", "") or "",
        posted_at=getattr(raw, "posted_at", None),
    )


async def upsert_discovered(
    db: AsyncSession, source: JobSource, jobs: list[RawJob], *, changed: list[Job] | None = None,
    seen: list[Job] | None = None,
) -> list[Job]:
    """Store unseen jobs; return only the rows inserted by this call.

    ``changed`` collects pre-existing rows whose description, title or location
    changed, once each, so the caller can update their scores.

    ``seen`` collects every pre-existing row this call met, changed or not,
    once each, so the caller can match rows another source stored first.

    Identity is ``(source.id, external_id)`` first, then ``dedup_hash`` — so the
    same posting seen on a second source refreshes the first row instead of
    creating another. A posting found by its ID that was retitled gets the new
    title and hash, so the second source still lands on it.

    Known miss (accepted): ``jobs.dedup_hash`` is globally unique, so the hash
    fallback also merges two postings of *one* source that carry different IDs
    but the same company/title/city — a repost, or two identical openings.
    The second is not stored; it is logged. Telling them apart needs a
    source-qualified hash column.
    """
    # Two sources can insert the same new hash in one tick: the lookup of both
    # misses, so the insert itself skips the conflict (ON CONFLICT DO NOTHING) and
    # the loser treats the winner's row as existing. Not a SAVEPOINT: pysqlite
    # opens no transaction before one, so its RELEASE would commit the job ahead
    # of its match.
    now = naive_utc_now()
    listed = {raw.external_id for raw in jobs}
    own_details = (source.config or {}).get("adapter") in DETAIL_ADAPTERS
    readable_sources = {
        sid for sid, config in await db.execute(select(JobSource.id, JobSource.config))
        if (config or {}).get("adapter") in DETAIL_ADAPTERS
    }
    inserted: list[Job] = []
    inserted_ids: set[int] = set()
    changed_ids = {job.id for job in changed} if changed is not None else set()
    seen_ids = {job.id for job in seen} if seen is not None else set()
    for raw in jobs:
        scoring_changed = False
        existing = None
        if raw.external_id:
            existing = (
                await db.execute(
                    select(Job).where(
                        Job.source_id == source.id, Job.external_id == raw.external_id
                    )
                )
            ).scalar_one_or_none()
        dedup_hash = dedup_key(raw.company, raw.title, raw.location)
        by_hash = None
        if existing is None or existing.dedup_hash != dedup_hash:
            by_hash = (
                await db.execute(select(Job).where(Job.dedup_hash == dedup_hash))
            ).scalar_one_or_none()
        if existing is None:
            existing = by_hash
            if (
                existing is not None
                and raw.external_id
                and existing.source_id == source.id
                and existing.external_id
            ):
                logger.info(
                    "source %s: posting %r merged into job %d (%r): same company/title/location",
                    source.name, raw.external_id, existing.id, existing.external_id,
                )
                if existing.external_id not in listed:
                    # Published again under a new ID, or the other of two identical openings
                    # is left: follow the one that is online. The old ID now reads "closed".
                    existing.external_id, existing.url = raw.external_id, raw.url
                    existing.apply_url = raw.apply_url or raw.url
                    # A search window shows two such postings in turn: no new verdict each time.
                    await _judge_again(db, existing, reposted=True, closed_only=not own_details)
        elif existing.dedup_hash != dedup_hash and by_hash is None:
            # Retitled posting: follow it, unless another row already owns the new hash.
            existing.title, existing.company = raw.title, raw.company
            existing.location, existing.dedup_hash = raw.location, dedup_hash
            scoring_changed = True
            await _judge_again(db, existing)
        if (
            seen is not None and existing is not None
            and existing.id not in inserted_ids and existing.id not in seen_ids
        ):
            seen.append(existing)
            seen_ids.add(existing.id)
        if (
            seen is not None and by_hash is not None and by_hash is not existing
            and by_hash.id not in inserted_ids and by_hash.id not in seen_ids
        ):
            seen.append(by_hash)
            seen_ids.add(by_hash.id)

        if existing is None:
            job = await db.scalar(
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
                    dedup_hash=dedup_hash,
                    raw_data=raw.raw_data,
                    first_seen_at=now,
                    last_seen_at=now,
                )
                .on_conflict_do_nothing(index_elements=["dedup_hash"])
                .returning(Job)
            )
            if job is not None:
                inserted.append(job)
                inserted_ids.add(job.id)
                continue
            # Lost the race: another session committed this hash since the lookup.
            existing = (
                await db.execute(select(Job).where(Job.dedup_hash == dedup_hash))
            ).scalar_one()
            if seen is not None and existing.id not in seen_ids:
                seen.append(existing)
                seen_ids.add(existing.id)

        if (
            own_details and existing.source_id == source.id
            and existing.external_id == raw.external_id
            and existing.last_seen_at and now - existing.last_seen_at > _REOPENED_AFTER
        ):
            # Listed again under the same ID after an absence. Without the absence, a list that
            # lags behind its own detail page would reopen it at every poll.
            await _judge_again(db, existing, reposted=True, closed_only=True)
        existing.last_seen_at = now
        if len(raw.description) > len(existing.description or ""):
            existing.description = raw.description
            scoring_changed = True
            if existing.source_id not in readable_sources and not posting_ref(existing.apply_url):
                # Otherwise the shortlist already read the posting itself.
                await _judge_again(db, existing)
        if (changed is not None and scoring_changed
                and existing.id not in inserted_ids and existing.id not in changed_ids):
            changed.append(existing)
            changed_ids.add(existing.id)
        if better_link(existing.apply_url, raw.apply_url, raw.source_name):
            existing.apply_method = raw.apply_method or (
                "external" if existing.apply_url else existing.apply_method
            )
            readable = posting_ref(existing.apply_url)
            existing.apply_url = raw.apply_url
            if posting_ref(raw.apply_url) and not readable:
                await _judge_again(db, existing)  # Its full text can be read now.
    return inserted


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
    described = {j.description for j in jobs if _repost_key(j)}
    reposted = {
        _repost_key(j)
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
        key = _repost_key(job)
        if job.id in matched_ids or (key and key in reposted):
            continue
        result = matcher.explain(raw_to_details(job), filters)
        floor = 0.0 if job.source_id in trusted else min_score
        if not result.passed_filters or result.score < floor:
            continue
        matched_ids.add(job.id)
        reposted.add(key)
        match = JobMatch(
            job_id=job.id,
            score=result.score,
            keyword_hits=_hits(result),
            score_basis=matcher.score_basis,
            provisional=result.provisional,
            location_unverified=result.location_unverified,
            batch_date=today,
            status="new",
        )
        db.add(match)
        created.append(match)
    await db.flush()
    return created


def _repost_key(job: Job) -> tuple[str, str, str] | None:
    """Same title, city and description = the same posting. None for a bare card."""
    description = job.description or ""
    if len(description) < PROVISIONAL_MIN_CHARS:
        return None
    city = (job.location or "").split(",")[0]
    return (job.title or "").strip().lower(), city.strip().lower(), description


def _hits(result: ScoreResult) -> dict[str, bool]:
    """``JobMatch.keyword_hits``: the posting's skills the CV covers, fully or by family."""
    return dict.fromkeys(result.covered + result.partial, True)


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
        result = matcher.explain(raw_to_details(job), filters)
        match.score = result.score
        match.keyword_hits = _hits(result)
        match.score_basis = matcher.score_basis
        match.provisional = result.provisional
        match.location_unverified = result.location_unverified
    await db.flush()
    return len(rows)
