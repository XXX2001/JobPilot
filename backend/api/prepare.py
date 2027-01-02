"""The prepare queue for the screens: pick jobs, see each form, check the filled tabs."""

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any, Literal, cast

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import ColumnElement, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.answers import PrivateValidationRoute
from backend.api.deps import DBSession
from backend.applier import handover, prepare
from backend.config import settings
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
    links: dict[int, Link] = Field(default_factory=dict[int, Link])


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
    model: str | None = None  # which model wrote the text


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
    #: Which CV went along: the adapted one, or the base CV and why.
    cv_note: str | None = None
    steps: int
    seconds: float
    requested_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    application_id: int | None
    application_status: str | None
    auto_picked: bool  # by autopilot, not by the owner
    unattended: bool  # the queue started it at Send, regardless of who picked it
    accepted_terms: list[str]  # ticked for the owner, in the words of the page
    questions: list[QuestionOut]
    answers: list[AnswerOut]


class TraceStep(BaseModel):
    """One step of a form, as the trace file holds it. Never the value of a field."""

    model_config = ConfigDict(extra="ignore")

    n: int
    t: str = ""
    kind: str = ""
    target: str = ""
    result: str = ""
    step: int | None = None
    model: str | None = None
    prompt_tokens: int | None = None
    answer_tokens: int | None = None
    model_s: float | None = None
    pace_s: float | None = None
    work_s: float | None = None
    page_changed: bool | None = None
    value_len: int | None = None


class TraceOut(BaseModel):
    steps: list[TraceStep]


class PauseOut(BaseModel):
    reason: Literal[
        "filling", "tabs", "daily_limit", "pace", "site_blocked", "form_model", "chrome",
        "autopilot", "hours", "signed_out", "attempts",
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


async def _output(db: AsyncSession, *conditions: ColumnElement[bool]) -> list[RequestOut]:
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
        questions.setdefault(question.job_match_id, []).append(
            QuestionOut.model_validate(question, from_attributes=True))
    return [
        RequestOut(
            **{key: getattr(row, key) for key in (
                "id", "job_match_id", "apply_url", "host", "status", "reason", "model", "steps",
                "seconds", "requested_at", "started_at", "finished_at", "application_id",
                "auto_picked", "cv_note",
            )},
            job_id=job_id,
            title=title,
            company=company,
            application_status=application_status,
            unattended=row.driver_revision is not None,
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
                    model=str(answer["model"]) if answer.get("model") else None,
                )
                for answer in cast(list[dict[str, Any]], row.new_answers or [])
            ],
        )
        for row, job_id, title, company, application_status, accepted_terms in rows
    ]


async def _queue(db: AsyncSession) -> QueueOut:
    from backend.applier.harness.form_config import form_driver_enabled

    pause = await prepare.pause_now(db)
    return QueueOut(
        requests=await _output(db, PrepareRequest.status != "closed"),
        pause=pause and PauseOut(
            reason=pause.reason, message=pause.message, until=pause.until  # type: ignore[arg-type]
        ),
        enabled=await form_driver_enabled(),
    )


@router.post("", response_model=QueueOut)
async def add_requests(body: PrepareInput, db: DBSession) -> QueueOut | JSONResponse:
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


@router.get("")
async def list_requests(db: DBSession) -> QueueOut:
    return await _queue(db)


@router.get("/{request_id}/trace")
async def trace(request_id: int, db: DBSession) -> TraceOut:
    """What the form driver did for this request, step by step. Empty before the first step."""
    row = await db.get(PrepareRequest, request_id)
    if row is None:
        raise HTTPException(404, "Request not found")
    steps: list[TraceStep] = []
    # The name of the folder is JobPilot's own; anything else is not read.
    if row.attempt_id and re.fullmatch(r"[0-9a-f]{12}", row.attempt_id):
        path = Path(settings.jobpilot_data_dir) / "attempts" / row.attempt_id / "steps.jsonl"
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            lines = []
        for line in lines[-500:]:
            try:
                steps.append(TraceStep.model_validate(json.loads(line)))
            except ValueError:
                continue  # a line cut by a crash
    return TraceOut(steps=steps)


@router.post("/check")
async def check(db: DBSession) -> CheckOut:
    """Read each waiting tab once. Only a confirmation there changes a state."""
    checked = await prepare.check_waiting(db)
    queue = await _queue(db)
    return CheckOut(**dict(queue), checked=[CheckedOut.model_validate(one) for one in checked])


@router.post("/{request_id}/close")
async def close_request(request_id: int, db: DBSession, request: Request) -> RequestOut:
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
