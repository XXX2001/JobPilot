"""The score of a stored job, for its page."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from sqlalchemy import select

from backend.api.deps import DBSession
from backend.models.job import Job, JobMatch

router = APIRouter(prefix="/api/jobs", tags=["jobs"], redirect_slashes=False)


class JobScoreOut(BaseModel):
    job_id: int
    score: float | None = None
    keyword_hits: dict[str, Any] | None = None


@router.get("/{job_id}/score")
async def get_job_score(job_id: int, db: DBSession) -> JobScoreOut:
    """The latest score; null for a job that no search has matched."""
    if await db.get(Job, job_id) is None:
        raise HTTPException(404, f"Job {job_id} not found")
    match = (await db.scalars(
        select(JobMatch).where(JobMatch.job_id == job_id)
        .order_by(JobMatch.matched_at.desc()).limit(1)
    )).first()
    if match is None:
        return JobScoreOut(job_id=job_id)
    return JobScoreOut(job_id=job_id, score=match.score, keyword_hits=match.keyword_hits)
