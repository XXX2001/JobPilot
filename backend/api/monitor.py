"""Discovery monitor API: per-source poll status, pause/resume, add a source.

The mutating routes need no guard of their own: ``AccessBoundary`` requires the
local session on every POST under ``/api``.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC, datetime, timedelta
from statistics import median
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException
from pydantic import AfterValidator, BaseModel, Field, StringConstraints
from sqlalchemy import ColumnElement, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.deps import DBSession
from backend.config import settings
from backend.models.job import Job, JobSource
from backend.monitor.poller import DEFAULT_INTERVAL_S, FALLBACK_INTERVAL_S
from backend.scraping.sources import ADAPTERS
from backend.utils.time import naive_utc_now

router = APIRouter(prefix="/api/monitor", tags=["monitor"], redirect_slashes=False)

LAG_WINDOW = timedelta(days=7)
#: Stored times are naive UTC; an answer says so.
AwareUTC = Annotated[datetime, AfterValidator(lambda moment: moment.replace(tzinfo=UTC))]

# The config keys each adapter reads without a default: missing, every poll would fail.
REQUIRED_CONFIG = {
    "ashby": ("slug",),
    "greenhouse": ("slug",),
    "indeed": ("what", "where"),
    "lever": ("slug",),
    "linkedin_guest": ("keywords", "location"),
    "smartrecruiters": ("slug",),
}


class SourceIn(BaseModel):
    adapter: str
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    config: dict[str, Any] = Field(default_factory=dict)
    interval_s: int | None = Field(default=None, gt=0)


class SourceOut(BaseModel):
    id: int
    name: str
    adapter: str
    enabled: bool
    interval_s: int
    last_scraped_at: AwareUTC | None
    next_poll_at: AwareUTC | None
    fail_count: int
    last_error: str | None
    jobs_seen: int
    median_lag_s: float | None


class StatusOut(BaseModel):
    enabled: bool
    sources: list[SourceOut]


class RefetchOut(BaseModel):
    sources: int


def _adapter(source: JobSource) -> str | None:
    """None for a source that no adapter reads, such as a page the owner added."""
    return str((source.config or {}).get("adapter") or "") or None


async def _outputs(db: AsyncSession, *which: ColumnElement[bool]) -> list[SourceOut]:
    """With the number of jobs seen and the median seconds from posted to first seen.

    The median covers the last 7 days and leaves the first poll out, which stamps all its jobs
    with one instant: they were already old when the monitor first looked.
    """
    sources = await db.scalars(select(JobSource).where(*which).order_by(JobSource.name))
    totals = {source_id: (number, first) for source_id, number, first in await db.execute(
        select(Job.source_id, func.count(), func.min(Job.first_seen_at))
        .where(Job.source_id.is_not(None)).group_by(Job.source_id)
    )}
    lags: defaultdict[int, list[float]] = defaultdict(list)
    for source_id, first_seen, posted in await db.execute(
        select(Job.source_id, Job.first_seen_at, Job.posted_at).where(
            Job.source_id.is_not(None), Job.posted_at.is_not(None),
            Job.first_seen_at >= naive_utc_now() - LAG_WINDOW,
        )
    ):
        if first_seen > totals[source_id][1]:
            lags[source_id].append((first_seen - posted).total_seconds())
    return [
        SourceOut(
            id=source.id, name=source.name, adapter=adapter, enabled=bool(source.enabled),
            interval_s=source.poll_interval_s
            or DEFAULT_INTERVAL_S.get(adapter, FALLBACK_INTERVAL_S),
            last_scraped_at=source.last_scraped_at, next_poll_at=source.next_poll_at,
            fail_count=source.fail_count or 0, last_error=source.last_error,
            jobs_seen=totals.get(source.id, (0, None))[0],
            median_lag_s=median(lags[source.id]) if source.id in lags else None,
        )
        for source in sources if (adapter := _adapter(source))
    ]


@router.get("/status")
async def status(db: DBSession) -> StatusOut:
    return StatusOut(enabled=bool(settings.MONITOR_ENABLED), sources=await _outputs(db))


@router.post("/refetch")
async def refetch(db: DBSession) -> RefetchOut:
    """Download full boards again to repair descriptions on the next monitor tick.

    A posting that left its board, or an Indeed posting older than its time
    window (72 h at most), cannot be repaired. Neither can a description that is
    longer than the new one: another source may have supplied the longer text.
    """
    sources = [source for source in await db.scalars(select(JobSource)) if _adapter(source)]
    for source in sources:
        source.etag = None
        if source.enabled:
            source.next_poll_at = None
    await db.commit()
    return RefetchOut(sources=len(sources))


@router.post("/sources/{source_id}/{action}")
async def switch(source_id: int, action: Literal["pause", "resume"], db: DBSession) -> SourceOut:
    source = await db.get(JobSource, source_id)
    if source is None or not _adapter(source):
        raise HTTPException(404, "Monitor source not found")
    source.enabled = action == "resume"
    if source.enabled:  # the owner asked: poll at the next tick, whatever failed before
        source.fail_count = 0
        source.next_poll_at = None
    await db.commit()
    return (await _outputs(db, JobSource.id == source_id))[0]


@router.post("/sources", status_code=201)
async def create_source(body: SourceIn, db: DBSession) -> SourceOut:
    if body.adapter not in ADAPTERS:
        known = ", ".join(sorted(ADAPTERS))
        raise HTTPException(422, f"Unknown adapter {body.adapter!r}; known: {known}")
    missing = [key for key in REQUIRED_CONFIG[body.adapter]
               if not str(body.config.get(key) or "").strip()]
    if missing:
        raise HTTPException(422, f"{body.adapter} needs config: {', '.join(missing)}")
    if await db.scalar(select(JobSource.id).where(JobSource.name == body.name)) is not None:
        raise HTTPException(409, f"A source named {body.name!r} already exists")
    source = JobSource(
        name=body.name, type="monitor", config={**body.config, "adapter": body.adapter},
        poll_interval_s=body.interval_s,
    )
    db.add(source)
    await db.commit()
    return (await _outputs(db, JobSource.id == source.id))[0]
