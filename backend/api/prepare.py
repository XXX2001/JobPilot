"""The prepare queue for the screens: pick jobs, see each form, check the filled tabs."""

from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import select

from backend.api.answers import PrivateValidationRoute
from backend.api.deps import DBSession
from backend.applier import handover, prepare
from backend.defaults import MAX_LEN_APPLY_URL
from backend.models import Application, Job, JobMatch, OpenQuestion, PrepareRequest

router = APIRouter(
    prefix="/api/prepare",
    tags=["prepare"],
    redirect_slashes=False,
    route_class=PrivateValidationRoute,
)
Link = Annotated[str, StringConstraints(max_length=MAX_LEN_APPLY_URL)]


class PrepareInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    match_ids: list[int] = Field(min_length=1, max_length=50)
    links: dict[int, Link] = Field(default_factory=dict)


class QuestionOut(BaseModel):
    id: int
    question: str
    options: list[str]
    kind: Literal["fact", "consent", "sensitive"]


class AnswerOut(BaseModel):
    question: str
    value: str
    new: bool  # not approved by the owner for these words yet
    written: bool  # a text by the model, not one of the owner's facts


class HandoverOut(BaseModel):
    """The form waits for the owner now and a phone link exists. The link itself is not here."""

    kind: Literal["captcha", "signin", "press"]
    expires_at: datetime


class RequestOut(BaseModel):
    id: int
    job_match_id: int
    job_id: int  # one job can have several matches
    title: str
    company: str
    apply_url: str
    host: str
    status: Literal["queued", "filling", "ready", "needs_owner", "failed", "closed"]
    #: What the owner does first in the tab, when the form stopped at one of these.
    waiting_for: Literal["signin", "captcha"] | None
    handover: HandoverOut | None = None
    reason: str | None
    model: str | None
    steps: int
    seconds: float
    requested_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    application_id: int | None
    application_status: str | None
    auto_picked: bool  # by autopilot, not by the owner
    accepted_terms: list[str]  # ticked for the owner, in the words of the page
    questions: list[QuestionOut]
    answers: list[AnswerOut]


class PauseOut(BaseModel):
    reason: Literal[
        "filling", "tabs", "daily_limit", "pace", "site_blocked", "form_model", "chrome",
        "autopilot", "hours", "signed_out",
    ]
    message: str
    until: datetime | None


class QueueOut(BaseModel):
    requests: list[RequestOut]
    pause: PauseOut | None  # why no queued form starts now
    enabled: bool  # a form model is chosen; without one nothing can be prepared


class CheckedOut(BaseModel):
    id: int
    outcome: Literal["confirmed", "open", "closed", "unreadable"]


class CheckOut(QueueOut):
    checked: list[CheckedOut]


def _handover(request_id: int) -> HandoverOut | None:
    found = handover.of_request(request_id)
    return found and HandoverOut(kind=found.kind, expires_at=found.expires_at)  # type: ignore[arg-type]


async def _output(db, *conditions) -> list[RequestOut]:
    rows = (await db.execute(
        select(PrepareRequest, Job.id, Job.title, Job.company, Application.status,
               Application.accepted_terms)
        .join(JobMatch, JobMatch.id == PrepareRequest.job_match_id)
        .join(Job, Job.id == JobMatch.job_id)
        .outerjoin(Application, Application.id == PrepareRequest.application_id)
        .where(*conditions)
        .order_by(PrepareRequest.requested_at, PrepareRequest.id)
        .execution_options(populate_existing=True)
    )).all()
    questions: dict[int, list[QuestionOut]] = {}
    for question in await db.scalars(
        select(OpenQuestion)
        .where(
            OpenQuestion.status == "open",
            OpenQuestion.job_match_id.in_([row.job_match_id for row, *_ in rows]),
        )
        .order_by(OpenQuestion.id)
    ):
        questions.setdefault(question.job_match_id, []).append(QuestionOut(
            id=question.id, question=question.question, options=question.options,
            kind=question.kind,
        ))
    return [
        RequestOut(
            **{key: getattr(row, key) for key in (
                "id", "job_match_id", "apply_url", "host", "status", "reason", "model", "steps",
                "seconds", "requested_at", "started_at", "finished_at", "application_id",
                "auto_picked",
            )},
            job_id=job_id,
            title=title,
            company=company,
            application_status=application_status,
            accepted_terms=accepted_terms or [],
            waiting_for=prepare.waiting_for(row),
            handover=_handover(row.id),
            questions=[] if row.status in ("queued", "closed")
            else questions.get(row.job_match_id, []),
            answers=[
                AnswerOut(
                    question=str(answer.get("question") or ""),
                    value=str(answer.get("value") or ""),
                    new=bool(answer.get("new", True)),
                    written=answer.get("fact_id") is None,
                )
                for answer in row.new_answers or []
            ],
        )
        for row, job_id, title, company, application_status, accepted_terms in rows
    ]


async def _queue(db) -> dict:
    from backend.applier.harness.form_config import form_driver_enabled

    pause = await prepare.pause_now(db)
    return {
        "requests": await _output(db, PrepareRequest.status != "closed"),
        "pause": pause and PauseOut(
            reason=pause.reason, message=pause.message, until=pause.until  # type: ignore[arg-type]
        ),
        "enabled": await form_driver_enabled(),
    }


@router.post("", response_model=QueueOut)
async def add_requests(body: PrepareInput, db: DBSession):
    """Queue the picked jobs. All of them or, with 409, none."""
    from backend.applier.harness.form_config import form_driver_enabled

    if not await form_driver_enabled():
        raise HTTPException(409, "Choose a form model in Settings first.")
    try:
        await prepare.enqueue(db, body.match_ids, body.links)
    except prepare.Refused as exc:
        return JSONResponse(
            {"detail": str(exc), "match_ids": exc.match_ids, "needs_link": exc.needs_link},
            status_code=409,
        )
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from None
    except ValueError:
        raise HTTPException(422, "One of the links is not valid.") from None
    return await _queue(db)


@router.get("", response_model=QueueOut)
async def list_requests(db: DBSession):
    return await _queue(db)


@router.post("/check", response_model=CheckOut)
async def check(db: DBSession):
    """Read each waiting tab once. Only a confirmation there changes a state."""
    checked = await prepare.check_waiting(db)
    return {**await _queue(db), "checked": checked}


@router.post("/{request_id}/close", response_model=RequestOut)
async def close_request(request_id: int, db: DBSession, request: Request):
    """Take a request off the list and close its tab. A running form stops shortly after."""
    row = await db.get(PrepareRequest, request_id)
    if row is None:
        raise HTTPException(404, "Request not found")
    try:
        if row.status != "closed":
            await prepare.close(db, row, request.app.state.apply_engine)
    except prepare.Refused as exc:
        raise HTTPException(409, str(exc)) from None
    return (await _output(db, PrepareRequest.id == request_id))[0]
