"""GET /api/today: what is new since the last visit, what needs the owner, and the week.

``UserProfile.last_dashboard_seen_at`` holds the previous visit. It is read and set in the
transaction that counts, so two quick calls do not both see the same "new" matches.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel
from sqlalchemy import func, or_, select

from backend.api.deps import DBSession
from backend.applier import STATUS_AWAITING_SUBMISSION, STATUS_NEEDS_VERIFICATION, SUCCESS_STATUSES
from backend.applier.daily_limit import DailyLimitGuard
from backend.applier.harness.outcome import MAYBE_SENT
from backend.browser import saved_sessions
from backend.models.application import Application
from backend.models.assist import PrepareRequest
from backend.models.job import Job, JobMatch
from backend.models.user import SiteCredential, UserProfile
from backend.utils.time import utc_now

router = APIRouter(prefix="/api/today", tags=["today"], redirect_slashes=False)


class MatchBrief(BaseModel):
    id: int
    job_id: int
    score: float
    status: str
    matched_at: str  # ISO 8601
    job_title: str | None = None
    company: str | None = None


class NewMatchesSection(BaseModel):
    since: str  # ISO 8601: matches after it are new
    high_confidence: list[MatchBrief] = []
    worth_reviewing: list[MatchBrief] = []
    skipped: list[MatchBrief] = []
    total: int


class BlockedAction(BaseModel):
    kind: Literal["broken_session", "pending_application"]
    count: int
    label: str
    href: str  # the screen to go to


class BlockedActionsSection(BaseModel):
    actions: list[BlockedAction]


class WeekStatsSection(BaseModel):
    applications_submitted: int
    daily_limit_used: int
    daily_limit_total: int
    response_rate: str


class TodayOut(BaseModel):
    new_matches: NewMatchesSection
    blocked_actions: BlockedActionsSection
    week_stats: WeekStatsSection


def _iso(when: datetime) -> str:
    return (when if when.tzinfo else when.replace(tzinfo=UTC)).isoformat()


Section = Literal["high_confidence", "worth_reviewing", "skipped"]
# The shortlist read the posting: its answer wins over the keyword score.
_BY_VERDICT: dict[str, Section] = {
    "apply": "high_confidence", "maybe": "worth_reviewing", "title_only": "worth_reviewing",
    "skip": "skipped",
}


def _section(match: JobMatch) -> Section:
    if match.triage == "skip" and match.owner_label == "want":
        return "worth_reviewing"  # the owner corrected the shortlist
    if match.triage in _BY_VERDICT:
        return _BY_VERDICT[match.triage]
    if match.provisional or 60 <= match.score < 80:
        return "worth_reviewing"
    return "high_confidence" if match.score >= 80 else "skipped"


async def _new_matches(db: DBSession, since: datetime) -> NewMatchesSection:
    rows = (await db.execute(
        select(JobMatch, Job)
        .join(Job, JobMatch.job_id == Job.id)
        .where(
            JobMatch.matched_at >= since,
            JobMatch.triage.is_distinct_from("closed"),
            JobMatch.owner_label.is_distinct_from("reject"),
        )
        .order_by(JobMatch.score.desc())
    )).all()
    out = NewMatchesSection(since=_iso(since), total=len(rows))
    for match, job in rows:
        getattr(out, _section(match)).append(MatchBrief(
            id=match.id, job_id=match.job_id, score=match.score, status=match.status,
            matched_at=_iso(match.matched_at), job_title=job.title, company=job.company))
    return out


async def _blocked(db: DBSession) -> list[BlockedAction]:
    # A stored login of an older version whose saved sign-in is gone.
    logins = await db.scalars(
        select(SiteCredential.site_name).where(SiteCredential.method.is_(None)))
    expired = sum(not saved_sessions.has_session(site) for site in set(logins))
    # Direct and assisted hand-offs only. An unresolved automatic send stays
    # visible in history without becoming an action for the owner.
    ended = select(PrepareRequest.application_id).where(
        PrepareRequest.auto_picked, PrepareRequest.status.in_(("failed", "closed")),
        PrepareRequest.application_id.is_not(None))
    waiting = await db.scalar(select(func.count(Application.id)).where(
        Application.status.in_([STATUS_AWAITING_SUBMISSION, STATUS_NEEDS_VERIFICATION]),
        or_(Application.notes.is_(None), Application.notes.not_like(f"{MAYBE_SENT}%")),
        Application.id.not_in(ended))) or 0
    actions = [
        BlockedAction(kind="broken_session", count=expired, href="/settings",
                      label=f"{expired} site login{'s' * (expired != 1)} expired"),
        BlockedAction(kind="pending_application", count=waiting, href="/tracker",
                      label=f"{waiting} application{'s' * (waiting != 1)} awaiting submission"),
    ]
    return [action for action in actions if action.count]


@router.get("")
async def get_today(request: Request, db: DBSession) -> TodayOut:
    now = utc_now()
    profile = await db.get(UserProfile, 1)
    since = (profile and profile.last_dashboard_seen_at) or now - timedelta(hours=24)
    # A read needs no session, so a page of another site could send this one. The owner's
    # "new since last visit" then stays as it is.
    if profile is not None and request.headers.get("sec-fetch-site") != "cross-site":
        profile.last_dashboard_seen_at = now
        await db.flush()
    sent = await db.scalar(select(func.count(Application.id)).where(
        Application.applied_at >= now - timedelta(days=7),
        Application.status.in_(SUCCESS_STATUSES))) or 0
    guard = await DailyLimitGuard.from_settings(db)
    out = TodayOut(
        new_matches=await _new_matches(db, since),
        blocked_actions=BlockedActionsSection(actions=await _blocked(db)),
        week_stats=WeekStatsSection(
            applications_submitted=sent, daily_limit_used=await guard.used_today(),
            daily_limit_total=guard.limit, response_rate="— (requires Gmail integration)"),
    )
    await db.commit()
    return out
