"""Routes that start an application and decide on its review."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import AfterValidator, BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.deps import DBSession
from backend.applier import autopilot, prepare
from backend.applier.daily_limit import DailyLimitExceeded, DailyLimitGuard
from backend.applier.engine import ApplicantInfo, ApplicationEngine, ApplyMode, ReviewConflict
from backend.applier.manual_apply import ApplicationResult
from backend.config import DATA_DIR
from backend.latex.artifacts import (
    ArtifactError,
    cv_file_name,
    ensure_base_cv_pdf,
    pdf_sha256,
    pin_for_attempt,
    resolve_base_source,
    validate_document,
)
from backend.models.document import TailoredDocument
from backend.models.job import Job, JobMatch
from backend.models.user import UserProfile

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/applications", tags=["applications"], redirect_slashes=False)

DocType = Literal["cv", "letter"]


def _web_address(value: str) -> str:
    if value and not value.startswith(("http://", "https://")):
        raise ValueError("apply_url must be http or https")
    return value


def _json_object(value: str) -> str:
    if value and not isinstance(json.loads(value), dict):  # a JSONDecodeError is a ValueError
        raise ValueError("additional_answers_json must be a JSON object")
    return value


class ApplyRequest(BaseModel):
    """What the owner chose. Without a CV chosen, the newest valid documents of the match are
    used, else the base CV. With one, a letter goes along only when it is chosen too."""

    method: Literal["auto", "assisted", "manual"] = "manual"
    cv_document_id: int | None = None
    use_base_cv: bool = False
    letter_document_id: int | None = None
    apply_url: Annotated[str, Field(max_length=2048), AfterValidator(_web_address)] = ""
    full_name: str = ""
    email: str = ""
    phone: str = ""
    location: str = ""
    additional_answers_json: Annotated[
        str, Field(max_length=5000), AfterValidator(_json_object)
    ] = ""


class _Documents:
    """The files of one attempt: what the owner selected is what is uploaded, byte for byte.

    Each is checked against its match, type and recorded hash, and copied into the folder of
    the attempt. A problem is an ArtifactError whose text is for the owner.
    """

    def __init__(
        self, db: AsyncSession, request: Request, match_id: int, profile: UserProfile | None
    ) -> None:
        self._db, self._request, self._match_id = db, request, match_id
        self._base = resolve_base_source(
            profile.base_cv_path if profile else None, DATA_DIR, "*.tex"
        )
        self._folder: Path | None = None  # of this attempt, once a document is in it
        self._cv_name: str | None = None

    async def name_cv(self, full_name: str) -> None:
        """The site shows the file name to the employer: the owner's name, not "cv.pdf". And
        another one for each application, so that the site's list of files is clear."""
        company = await self._db.scalar(
            select(Job.company)
            .join(JobMatch, JobMatch.job_id == Job.id)
            .where(JobMatch.id == self._match_id)
        )
        self._cv_name = cv_file_name(full_name, company, DATA_DIR / "attempts")

    def _pin(self, path: Path, digest: str, doc_type: DocType) -> Path:
        name = self._cv_name if doc_type == "cv" else None
        pinned = pin_for_attempt(path, digest, DATA_DIR, name=name, folder=self._folder)
        self._folder = pinned.parent
        return pinned

    def _checked(self, doc: TailoredDocument | None, doc_type: DocType) -> Path:
        path = validate_document(
            doc, match_id=self._match_id, doc_type=doc_type, data_dir=DATA_DIR
        )
        assert doc is not None and doc.pdf_sha256 is not None  # validated just now
        return self._pin(path, doc.pdf_sha256, doc_type)

    async def _base_cv(self) -> Path:
        if self._base is None:
            raise ArtifactError("No base CV is configured; upload one in Settings → Profile.")
        pipeline = self._request.app.state.cv_pipeline
        published = await ensure_base_cv_pdf(self._base, DATA_DIR, pipeline.compile_base_cv)
        digest = pdf_sha256(published)
        if digest is None:
            raise ArtifactError("The compiled base CV is not a valid PDF.")
        return self._pin(published, digest, "cv")

    async def _pick(self, doc_id: int, doc_type: DocType) -> Path:
        return self._checked(await self._db.get(TailoredDocument, doc_id), doc_type)

    async def _newest_valid(self, doc_type: DocType) -> Path | None:
        rows = await self._db.scalars(
            select(TailoredDocument)
            .where(
                TailoredDocument.job_match_id == self._match_id,
                TailoredDocument.doc_type == doc_type,
            )
            .order_by(TailoredDocument.created_at.desc(), TailoredDocument.id.desc())
        )
        for doc in rows:
            try:
                return self._checked(doc, doc_type)
            except ArtifactError as exc:
                logger.warning("Skipping document %d of match %d: %s", doc.id, self._match_id, exc)
        return None

    async def select(self, body: ApplyRequest) -> tuple[Path | None, Path | None]:
        """The CV and the letter. No CV at all is None: a manual attempt just opens the link."""
        if body.use_base_cv and body.cv_document_id is not None:
            raise ArtifactError("Choose either the base CV or a tailored CV, not both.")
        if body.use_base_cv or body.cv_document_id is not None:
            cv = (
                await self._base_cv()
                if body.cv_document_id is None
                else await self._pick(body.cv_document_id, "cv")
            )
            chosen = body.letter_document_id
            return cv, await self._pick(chosen, "letter") if chosen else None
        cv = await self._newest_valid("cv")
        if cv is None and self._base is not None:
            cv = await self._base_cv()
        return cv, await self._newest_valid("letter")


def _applicant(body: ApplyRequest, profile: UserProfile | None) -> ApplicantInfo:
    """What the request says of the applicant, filled up from the profile."""
    given = json.loads(body.additional_answers_json or "{}")
    if profile is None:
        return ApplicantInfo(
            full_name=body.full_name,
            email=body.email,
            phone=body.phone,
            location=body.location,
            additional_answers_json=body.additional_answers_json,
        )
    answers: dict[str, Any] = given or dict(profile.additional_info or {})
    for name in ("linkedin_url", "driver_license", "mobility"):
        if value := getattr(profile, name):
            answers.setdefault(name, value)
    return ApplicantInfo(
        full_name=body.full_name or profile.full_name or "",
        email=body.email or profile.email or "",
        phone=body.phone or profile.phone or "",
        location=body.location or profile.location or "",
        linkedin_url=profile.linkedin_url or "",
        additional_answers_json=json.dumps(answers) if answers else "",
    )


async def application_inputs(
    match_id: int, body: ApplyRequest, db: AsyncSession, request: Request
) -> tuple[ApplicantInfo, Path | None, Path | None]:
    """The applicant, the CV and the letter for one attempt, also for the prepare queue.

    Raises :class:`ArtifactError` with a user-facing reason.
    """
    profile = await db.get(UserProfile, 1)
    applicant = _applicant(body, profile)
    documents = _Documents(db, request, match_id, profile)
    await documents.name_cv(applicant.full_name)
    cv, letter = await documents.select(body)
    await db.commit()  # a row from before the hashes got its own on first use
    logger.info("Documents of match %d: cv=%s letter=%s", match_id, cv, letter)
    return applicant, cv, letter


@router.post("/{match_id}/apply")
async def apply_to_job(
    match_id: int, body: ApplyRequest, db: DBSession, request: Request
) -> ApplicationResult:
    """Start one application, in the way the owner chose."""
    # No replay of a job that was sent, or that a filled form can still send.
    replay = await prepare.blocking_application(db, match_id, body.apply_url)
    if replay is not None:
        raise HTTPException(409, prepare.blocked_message(replay))
    mode = ApplyMode(body.method)
    if mode == ApplyMode.AUTO and not await autopilot.may_press_send(db):
        raise HTTPException(
            409,
            "Automatic submission is disabled: JobPilot cannot yet verify that a site accepted "
            "an application. Use the assisted method (prefill, then you submit), switch "
            "autopilot on in Settings, or set JOBPILOT_AUTO_SUBMIT_ENABLED=true to accept the "
            "risk.",
        )
    job = await db.scalar(
        select(Job).join(JobMatch, JobMatch.job_id == Job.id).where(JobMatch.id == match_id)
    )
    try:
        applicant, cv, letter = await application_inputs(match_id, body, db, request)
    except ArtifactError as exc:
        raise HTTPException(409, str(exc)) from exc
    engine: ApplicationEngine = request.app.state.apply_engine
    return await engine.apply(
        job_match_id=match_id,
        mode=mode,
        db=db,
        apply_url=body.apply_url or ((job.apply_url or job.url or "") if job else ""),
        applicant=applicant,
        cv_pdf=cv,
        letter_pdf=letter,
    )


@router.get("/{job_id}/review-state")
async def get_review_state(job_id: int, request: Request) -> dict[str, Any]:
    """The open review, for a page that lost its WebSocket message."""
    review = request.app.state.apply_engine.get_pending_review(job_id)
    if review is None:
        raise HTTPException(404, "No pending review")
    return review


class ReviewDecisionRequest(BaseModel):
    """The owner's decision on one state of a review."""

    review_id: str = Field(min_length=1, max_length=64)
    revision: int = Field(ge=1)
    decision: Literal["approve", "cancel"]
    #: Corrections to apply before submit (selector → value), part of the approval.
    fields: dict[str, str] = Field(default_factory=dict, max_length=200)
    #: Made by the page; a retry of a lost response reuses it.
    idempotency_key: str = Field(min_length=8, max_length=128)


class ReviewDecisionAck(BaseModel):
    job_id: int
    review_id: str
    revision: int
    decision: Literal["approve", "cancel"]
    accepted_at: str


@router.post("/{job_id}/review-decision")
async def decide_review(
    job_id: int, body: ReviewDecisionRequest, request: Request, db: DBSession
) -> ReviewDecisionAck:
    """Approve, with corrections, or cancel the review that waits.

    409 when it is unknown, decided already or not the current revision; the same request
    again gets the same answer. 409 too when an approval would send on a day whose limit is
    reached (a review from before midnight, UTC): the review stays open.
    """
    engine: ApplicationEngine = request.app.state.apply_engine
    reservation = engine.reservation_for(job_id) if body.decision == "approve" else None
    try:
        if reservation is not None:
            await (await DailyLimitGuard.from_settings(db)).renew_for_today(reservation)
        return ReviewDecisionAck(**engine.decide(job_id, **body.model_dump()))
    except DailyLimitExceeded as exc:
        raise HTTPException(
            409, f"{exc} Cancel this review, or approve it after the limit resets."
        ) from exc
    except ReviewConflict as exc:
        raise HTTPException(409, str(exc)) from exc
