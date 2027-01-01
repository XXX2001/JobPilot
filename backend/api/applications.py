"""Routes for the applications and their events."""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict
from sqlalchemy import ColumnElement, exists, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

# The prepare queue of the applier reads these two and DATA_DIR from here.
from backend.api.apply import ApplyRequest, application_inputs
from backend.api.deps import DBSession
from backend.applier import (
    BLOCKS_NEW_ATTEMPT,
    LEGACY_APPLIED_ALIASES,
    STATUS_APPLIED,
    STATUS_PENDING,
    UNRESOLVED_STATUSES,
    prepare,
)
from backend.applier.daily_limit import DailyLimitGuard
from backend.applier.recorder import mark_submitted
from backend.config import DATA_DIR
from backend.models.application import Application, ApplicationEvent
from backend.models.assist import PrepareRequest
from backend.models.gmail import ApplicationCorrespondence, GmailMessage
from backend.models.job import Job, JobMatch
from backend.utils.time import utc_now

router = APIRouter(prefix="/api/applications", tags=["applications"], redirect_slashes=False)

ApplicationStatus = Literal[
    "pending", "applied", "cancelled", "failed", "awaiting_submission",
    "needs_verification", "interview", "offer", "rejected",
]
EventType = Literal[
    "pending", "applied", "cancelled", "failed", "interview", "offer", "rejected", "viewed",
    "follow_up", "follow_up_due",
    "heard_back", "note",  # no state of their own: the application stays "applied"
]


_ANSWERS = ("interview_invite", "offer", "rejection", "info_request")


class ApplicationEventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    application_id: int
    event_type: str
    details: str | None
    event_date: datetime


class ApplicationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    job_match_id: int | None
    method: str
    status: str
    applied_at: datetime | None
    notes: str | None
    error_log: str | None
    created_at: datetime
    # "destination" | "user" | "legacy_unknown" for applied rows.
    confirmation_source: str | None = None
    confirmation_evidence: str | None = None
    # The notices and terms that JobPilot accepted for the owner, in the words of the page.
    accepted_terms: list[str] | None = None
    events: list[ApplicationEventOut] = []
    job_title: str | None = None
    company: str | None = None
    location: str | None = None
    url: str | None = None
    # The form that JobPilot filled for it: its steps are at /api/prepare/{request_id}/trace.
    request_id: int | None = None
    steps: int = 0
    cv_note: str | None = None
    # The newest linked mail that answers; an automatic "we received it" is not an answer.
    reply_category: str | None = None
    reply_at: datetime | None = None


class ApplicationListOut(BaseModel):
    applications: list[ApplicationOut]
    total: int


class CreateApplicationRequest(BaseModel):
    job_match_id: int | None = None
    method: Literal["auto", "assisted", "manual"] = "manual"
    status: ApplicationStatus = "pending"
    notes: str | None = None


class UpdateApplicationRequest(BaseModel):
    status: ApplicationStatus | None = None
    notes: str | None = None
    applied_at: datetime | None = None
    error_log: str | None = None


class CreateEventRequest(BaseModel):
    event_type: EventType
    details: str | None = None


class LimitStatusOut(BaseModel):
    used: int
    limit: int
    resets_at: datetime  # the next UTC midnight


async def _outputs(
    db: AsyncSession, *where: ColumnElement[bool], skip: int = 0, limit: int = 1
) -> list[ApplicationOut]:
    """The applications that match, newest first, each with its job and its events."""
    rows = (
        await db.execute(
            select(Application, Job)
            .outerjoin(JobMatch, Application.job_match_id == JobMatch.id)
            .outerjoin(Job, JobMatch.job_id == Job.id)
            .where(*where)
            .order_by(Application.created_at.desc())
            .offset(skip)
            .limit(limit)
        )
    ).all()
    ids = [application.id for application, _ in rows]
    events: defaultdict[int, list[ApplicationEventOut]] = defaultdict(list)
    for event in await db.scalars(
        select(ApplicationEvent)
        .where(ApplicationEvent.application_id.in_(ids))
        .order_by(ApplicationEvent.event_date)
    ):
        events[event.application_id].append(ApplicationEventOut.model_validate(event))
    forms = {
        application_id: {"request_id": request_id, "steps": steps, "cv_note": cv_note}
        for application_id, request_id, steps, cv_note in await db.execute(
            select(PrepareRequest.application_id, PrepareRequest.id, PrepareRequest.steps,
                   PrepareRequest.cv_note)
            .where(PrepareRequest.application_id.in_(ids))
            .order_by(PrepareRequest.id)
        )
    }
    replies = {
        application_id: {"reply_category": category, "reply_at": received_at}
        for application_id, category, received_at in await db.execute(
            select(ApplicationCorrespondence.application_id, GmailMessage.category,
                   GmailMessage.received_at)
            .join(GmailMessage, GmailMessage.id == ApplicationCorrespondence.message_id)
            .where(ApplicationCorrespondence.application_id.in_(ids),
                   ApplicationCorrespondence.direction == "inbound",
                   GmailMessage.category.not_in(("ats_ack", "noise")))
            # The last one wins: a sorted mail before one that could not be sorted.
            .order_by(GmailMessage.category.in_(_ANSWERS), GmailMessage.received_at)
        )
    }
    return [
        ApplicationOut.model_validate(application).model_copy(
            update={
                **forms.get(application.id, {}),
                **replies.get(application.id, {}),
                "events": events[application.id],
                "job_title": job.title if job else None,
                "company": job.company if job else None,
                "location": job.location if job else None,
                "url": job.url if job else None,
            }
        )
        for application, job in rows
    ]


async def _application(application_id: int, db: AsyncSession) -> Application:
    application = await db.get(Application, application_id)
    if application is None:
        raise HTTPException(404, f"Application {application_id} not found")
    return application


def _needs_follow_up() -> ColumnElement[bool]:
    """A follow-up is due, and the owner has written none since."""
    due, done = aliased(ApplicationEvent), aliased(ApplicationEvent)
    return exists().where(
        due.application_id == Application.id,
        due.event_type == "follow_up_due",
        ~exists().where(
            done.application_id == Application.id,
            done.event_type == "follow_up",
            done.event_date > due.event_date,
        ),
    )


@router.post("", status_code=201)
async def create_application(body: CreateApplicationRequest, db: DBSession) -> ApplicationOut:
    application = Application(**body.model_dump())
    db.add(application)
    await db.commit()
    await db.refresh(application)
    return ApplicationOut.model_validate(application)


@router.get("")
async def list_applications(
    db: DBSession,
    skip: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    status: str | None = None,
    needs_follow_up: bool = False,
) -> ApplicationListOut:
    """Applications, newest first. ``status=applied`` also finds the rows that older versions
    stored under another word."""
    where: list[ColumnElement[bool]] = []
    if status:
        older = LEGACY_APPLIED_ALIASES if status == STATUS_APPLIED else ()
        where.append(Application.status.in_([status, *older]))
    if needs_follow_up:
        where.append(_needs_follow_up())
    return ApplicationListOut(
        applications=await _outputs(db, *where, skip=skip, limit=limit),
        total=await db.scalar(select(func.count(Application.id)).where(*where)) or 0,
    )


@router.get("/limit-status")
async def get_limit_status(db: DBSession) -> LimitStatusOut:
    """Today's applications against the daily limit, as the engine counts them."""
    guard = await DailyLimitGuard.from_settings(db)
    midnight = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    return LimitStatusOut(
        used=await guard.used_today(), limit=guard.limit, resets_at=midnight + timedelta(days=1)
    )


@router.get("/{application_id}")
async def get_application(application_id: int, db: DBSession) -> ApplicationOut:
    await _application(application_id, db)
    return (await _outputs(db, Application.id == application_id))[0]


@router.patch("/{application_id}")
async def update_application(
    application_id: int, body: UpdateApplicationRequest, db: DBSession
) -> ApplicationOut:
    """Change what is given. Marking an application as applied is the owner's word for it."""
    application = await _application(application_id, db)
    given_up = (
        body.status is not None
        and application.status in UNRESOLVED_STATUSES
        and body.status not in BLOCKS_NEW_ATTEMPT
    )
    if body.status == STATUS_APPLIED:
        if application.status != STATUS_APPLIED:
            application.confirmation_source = "user"
            application.applied_at = application.applied_at or utc_now()
        match = await db.get(JobMatch, application.job_match_id or 0)
        if match is not None:
            match.status = "applied"
    for name, value in body.model_dump(exclude_none=True).items():
        setattr(application, name, value)
    await db.commit()
    if given_up:
        await prepare.close_tabs_of(db, application_id)
    return await get_application(application_id, db)


async def _unresolved(application_id: int, db: AsyncSession, request: Request) -> Application:
    application = await _application(application_id, db)
    engine = request.app.state.apply_engine
    if (
        application.status == STATUS_PENDING
        and engine.reservation_for(application.job_match_id) == application_id
    ):
        raise HTTPException(409, "JobPilot is still working on this application.")
    if application.status not in UNRESOLVED_STATUSES:
        raise HTTPException(
            409, f"Application {application_id} is {application.status!r}; nothing to confirm."
        )
    return application


@router.post("/{application_id}/confirm-submitted")
async def confirm_submitted(
    application_id: int, db: DBSession, request: Request
) -> ApplicationOut:
    """The owner says that a prepared or unverified application was sent."""
    await _unresolved(application_id, db, request)
    if not await mark_submitted(db, application_id, source="user"):
        raise HTTPException(409, "This application has changed. Reload the page.")
    await db.commit()
    return await get_application(application_id, db)


@router.post("/{application_id}/not-sent", response_model=ApplicationOut)
async def not_sent(
    application_id: int, db: DBSession, request: Request, sure: bool = False
) -> ApplicationOut | JSONResponse:
    """The owner says that a prepared or unverified application was not sent.

    It becomes ``cancelled``, its filled tab is closed and the job may be prepared again.
    409 when the tab cannot be closed, seems to show a confirmation, or is not known. With
    ``can_confirm`` in the answer, the same call with ``?sure=true`` goes through.
    """
    application = await _unresolved(application_id, db, request)
    try:
        await prepare.release_not_sent(db, application, sure=sure)
    except prepare.Refused as exc:
        return JSONResponse({"detail": str(exc), "can_confirm": exc.can_confirm}, status_code=409)
    return await get_application(application_id, db)


@router.post("/{application_id}/events", status_code=201)
async def add_application_event(
    application_id: int, body: CreateEventRequest, db: DBSession
) -> ApplicationEventOut:
    await _application(application_id, db)
    event = ApplicationEvent(application_id=application_id, **body.model_dump())
    db.add(event)
    await db.commit()
    await db.refresh(event)
    return ApplicationEventOut.model_validate(event)


__all__ = ["DATA_DIR", "ApplyRequest", "application_inputs", "router"]
