"""Counts and rates over applications and matches (/api/analytics)."""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Optional

from fastapi import APIRouter, Query
from pydantic import BaseModel
from sqlalchemy import func, select

from backend.api.deps import DBSession
from backend.applier import POSSIBLY_SUBMITTED_STATUSES, STATUS_NEEDS_VERIFICATION
from backend.models.application import Application
from backend.utils.time import utc_now

logger = logging.getLogger(__name__)

SENT_STATUSES = POSSIBLY_SUBMITTED_STATUSES - {STATUS_NEEDS_VERIFICATION}

router = APIRouter(prefix="/api/analytics", tags=["analytics"], redirect_slashes=False)


# ─── Response schemas ─────────────────────────────────────────────────────────


class AnalyticsSummary(BaseModel):
    total_apps: int
    apps_this_week: int
    response_rate: float
    avg_match_score: Optional[float]


class DailyTrend(BaseModel):
    date: str
    count: int


class AnalyticsTrends(BaseModel):
    trends: list[DailyTrend]
    days: int


# ─── Routes ───────────────────────────────────────────────────────────────────


@router.get("/summary", response_model=AnalyticsSummary)
async def get_analytics_summary(db: DBSession):
    """Return high-level application statistics."""
    # Total sent applications
    total_stmt = (
        select(func.count()).select_from(Application).where(Application.status.in_(SENT_STATUSES))
    )
    total_apps = (await db.execute(total_stmt)).scalar_one()

    # Sent applications this week (last 7 days)
    week_ago = utc_now() - timedelta(days=7)
    week_stmt = (
        select(func.count()).select_from(Application).where(
            Application.created_at >= week_ago, Application.status.in_(SENT_STATUSES)
        )
    )
    apps_this_week = (await db.execute(week_stmt)).scalar_one()

    # Response rate: apps with status 'interview', 'offer', or 'rejected' / sent
    responded_statuses = ("interview", "offer", "rejected")
    responded_stmt = (
        select(func.count())
        .select_from(Application)
        .where(Application.status.in_(responded_statuses))
    )
    responded = (await db.execute(responded_stmt)).scalar_one()
    response_rate = round(responded / total_apps * 100, 1) if total_apps > 0 else 0.0

    avg_match_score: Optional[float] = None
    try:
        from backend.models.job import JobMatch

        avg_stmt = select(func.avg(JobMatch.score))
        avg_result = (await db.execute(avg_stmt)).scalar_one_or_none()
        if avg_result is not None:
            avg_match_score = round(float(avg_result), 1)
    except Exception:
        pass

    return AnalyticsSummary(
        total_apps=total_apps,
        apps_this_week=apps_this_week,
        response_rate=response_rate,
        avg_match_score=avg_match_score,
    )


@router.get("/trends", response_model=AnalyticsTrends)
async def get_analytics_trends(
    db: DBSession,
    days: int = Query(30, ge=1, le=365),
):
    """Return applications per day for the last N days."""
    cutoff = utc_now() - timedelta(days=days)

    # Fetch sent applications within range
    stmt = select(Application.created_at).where(
        Application.created_at >= cutoff, Application.status.in_(SENT_STATUSES)
    )
    result = await db.execute(stmt)
    created_dates = result.scalars().all()

    # Aggregate by day
    day_counts: dict[str, int] = {}
    for created_at in created_dates:
        day_str = created_at.strftime("%Y-%m-%d")
        day_counts[day_str] = day_counts.get(day_str, 0) + 1

    # Fill in zero-count days for continuity
    trends: list[DailyTrend] = []
    today = utc_now().date()
    for i in range(days - 1, -1, -1):
        day = today - timedelta(days=i)
        day_str = day.strftime("%Y-%m-%d")
        trends.append(DailyTrend(date=day_str, count=day_counts.get(day_str, 0)))

    return AnalyticsTrends(trends=trends, days=days)
