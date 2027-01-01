"""Shared dependencies of the routes."""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from backend.database import get_db
from backend.models.job import Job, JobMatch

DBSession = Annotated[AsyncSession, Depends(get_db)]


async def _match(match_id: int, db: DBSession) -> JobMatch:
    match = await db.get(JobMatch, match_id)
    if match is None:
        raise HTTPException(status_code=404, detail=f"Match {match_id} not found")
    return match


FoundMatch = Annotated[JobMatch, Depends(_match)]  # the ``match_id`` of the path, or a 404


async def _job(match: FoundMatch, db: DBSession) -> Job:
    return await db.get_one(Job, match.job_id)


MatchJob = Annotated[Job, Depends(_job)]  # the job of that match
