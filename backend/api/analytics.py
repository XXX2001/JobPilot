"""Counts and rates over applications and matches (/api/analytics)."""

from __future__ import annotations

from collections import Counter
from datetime import timedelta
from typing import Annotated

from fastapi import APIRouter, Query
from pydantic import BaseModel
from sqlalchemy import ColumnElement, func, select

from backend.api.deps import DBSession
from backend.applier import POSSIBLY_SUBMITTED_STATUSES, STATUS_NEEDS_VERIFICATION
from backend.models.application import Application
from backend.models.job import JobMatch
from backend.utils.time import utc_now

SENT_STATUSES = POSSIBLY_SUBMITTED_STATUSES - {STATUS_NEEDS_VERIFICATION}
_SENT = Application.status.in_(SENT_STATUSES)

router = APIRouter(prefix="/api/analytics", tags=["analytics"], redirect_slashes=False)


class AnalyticsSummary(BaseModel):
    total_apps: int
    apps_this_week: int
    response_rate: float  # percent of the sent applications that an employer answered
    avg_match_score: float | None


class DailyTrend(BaseModel):
    date: str
    count: int


class AnalyticsTrends(BaseModel):
    trends: list[DailyTrend]
    days: int


@router.get("/summary")
async def get_analytics_summary(db: DBSession) -> AnalyticsSummary:
    async def count(*which: ColumnElement[bool]) -> int:
        query = select(func.count()).select_from(Application).where(*which)
        return await db.scalar(query) or 0

    sent = await count(_SENT)
    answered = await count(Application.status.in_(("interview", "offer", "rejected")))
    score = await db.scalar(select(func.avg(JobMatch.score)))
    return AnalyticsSummary(
        total_apps=sent,
        apps_this_week=await count(_SENT, Application.created_at >= utc_now() - timedelta(days=7)),
        response_rate=round(answered / sent * 100, 1) if sent else 0.0,
        avg_match_score=None if score is None else round(score, 1),
    )


@router.get("/trends")
async def get_analytics_trends(
    db: DBSession, days: Annotated[int, Query(ge=1, le=365)] = 30
) -> AnalyticsTrends:
    """Applications sent per day, with the days that had none."""
    now = utc_now()
    sent = await db.scalars(
        select(Application.created_at)
        .where(Application.created_at >= now - timedelta(days=days), _SENT)
    )
    per_day = Counter(moment.date() for moment in sent)
    dates = [now.date() - timedelta(days=ago) for ago in reversed(range(days))]
    return AnalyticsTrends(
        days=days, trends=[DailyTrend(date=str(day), count=per_day[day]) for day in dates]
    )
