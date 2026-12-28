"""Routes for stored jobs and scores."""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict
from sqlalchemy import func, select

from backend.api.deps import DBSession
from backend.models.job import Job, JobMatch

router = APIRouter(prefix="/api/jobs", tags=["jobs"], redirect_slashes=False)


class JobOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    title: str
    company: str
    location: Optional[str] = None
    salary_text: Optional[str] = None
    salary_min: Optional[int] = None
    salary_max: Optional[int] = None
    description: Optional[str] = None
    url: str
    apply_url: Optional[str] = None
    posted_at: Optional[datetime] = None
    scraped_at: datetime
    score: Optional[float] = None


class JobListOut(BaseModel):
    jobs: list[JobOut]
    total: int


class JobScoreOut(BaseModel):
    job_id: int
    score: Optional[float] = None
    keyword_hits: Optional[dict] = None


# ─── Routes ───────────────────────────────────────────────────────────────────


@router.get("", response_model=JobListOut)
async def list_jobs(
    db: DBSession,
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
    min_score: Optional[float] = Query(None),
):
    """List all scraped jobs with optional score filter."""
    stmt = select(Job).order_by(Job.scraped_at.desc()).offset(skip).limit(limit)
    result = await db.execute(stmt)
    jobs = result.scalars().all()

    # Bulk-fetch the latest JobMatch score per job_id in a single query
    # (replaces a 1+N per-job lookup). Works on any backend (SQLite/Postgres).
    job_ids = [j.id for j in jobs]
    scores_by_job: dict[int, float] = {}
    if job_ids:
        match_stmt = (
            select(JobMatch.job_id, JobMatch.score, JobMatch.matched_at)
            .where(JobMatch.job_id.in_(job_ids))
            .order_by(JobMatch.matched_at.desc())
        )
        match_rows = await db.execute(match_stmt)
        for jid, score, _matched_at in match_rows.all():
            # First row per job_id wins (already sorted desc by matched_at)
            if jid not in scores_by_job:
                scores_by_job[jid] = score

    # Attach scores and apply optional min_score filter
    job_outs: list[JobOut] = []
    for job in jobs:
        score_row = scores_by_job.get(job.id)
        if min_score is not None and (score_row is None or score_row < min_score):
            continue
        job_outs.append(
            JobOut(
                id=job.id,
                title=job.title,
                company=job.company,
                location=job.location,
                salary_text=job.salary_text,
                salary_min=job.salary_min,
                salary_max=job.salary_max,
                description=job.description,
                url=job.url,
                apply_url=job.apply_url,
                posted_at=job.posted_at,
                scraped_at=job.scraped_at,
                score=score_row,
            )
        )

    # Total count
    count_stmt = select(func.count()).select_from(Job)
    total = (await db.execute(count_stmt)).scalar_one()

    return JobListOut(jobs=job_outs, total=total)


@router.get("/{job_id}", response_model=JobOut)
async def get_job(job_id: int, db: DBSession):
    """Get a single job by ID."""
    stmt = select(Job).where(Job.id == job_id)
    result = await db.execute(stmt)
    job = result.scalar_one_or_none()
    if job is None:
        raise HTTPException(status_code=404, detail=f"Job {job_id} not found")

    # Latest score
    match_stmt = (
        select(JobMatch.score)
        .where(JobMatch.job_id == job_id)
        .order_by(JobMatch.matched_at.desc())
        .limit(1)
    )
    score_row = (await db.execute(match_stmt)).scalar_one_or_none()

    return JobOut(
        id=job.id,
        title=job.title,
        company=job.company,
        location=job.location,
        salary_text=job.salary_text,
        salary_min=job.salary_min,
        salary_max=job.salary_max,
        description=job.description,
        url=job.url,
        apply_url=job.apply_url,
        posted_at=job.posted_at,
        scraped_at=job.scraped_at,
        score=score_row,
    )


@router.get("/{job_id}/score", response_model=JobScoreOut)
async def get_job_score(job_id: int, db: DBSession) -> JobScoreOut:
    """Return the latest match score for a job."""
    stmt = select(Job).where(Job.id == job_id)
    job = (await db.execute(stmt)).scalar_one_or_none()
    if job is None:
        raise HTTPException(status_code=404, detail=f"Job {job_id} not found")

    match_stmt = (
        select(JobMatch)
        .where(JobMatch.job_id == job_id)
        .order_by(JobMatch.matched_at.desc())
        .limit(1)
    )
    match = (await db.execute(match_stmt)).scalar_one_or_none()
    if match is None:
        return JobScoreOut(job_id=job_id, score=None)

    return JobScoreOut(job_id=job_id, score=match.score, keyword_hits=match.keyword_hits)
