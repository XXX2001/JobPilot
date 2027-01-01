"""The application engine: one attempt from the request to its recorded outcome."""

from __future__ import annotations

import asyncio
import logging
from collections import OrderedDict
from datetime import timezone
from enum import Enum
from pathlib import Path
from typing import Literal, TypedDict, assert_never

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.applier import (
    RESULT_CANCELLED,
    RESULT_FAILED,
    RESULT_NEEDS_VERIFICATION,
    autopilot,
    prepare,
)
from backend.applier.daily_limit import DailyLimitExceeded, DailyLimitGuard
from backend.applier.manual_apply import ApplicationResult, open_for_owner
from backend.applier.recorder import ApplicationRecorder, note_write_failed
from backend.applier.review import Attempt, JobKey, ReviewSnapshot
from backend.applier.site_policy import may_automate, owner_message
from backend.config import settings
from backend.database import AsyncSessionLocal
from backend.defaults import (
    MAX_LEN_ADDITIONAL_ANSWERS,
    MAX_LEN_EMAIL,
    MAX_LEN_LOCATION,
    MAX_LEN_PHONE,
)
from backend.security.sanitizer import sanitize_url
from backend.utils.time import naive_utc_now, utc_now

logger = logging.getLogger(__name__)

NO_FORM_MODEL = (
    "No form model is chosen, so JobPilot filled nothing. Choose one under Settings, Form model, "
    "or complete the application at the link."
)


class ApplyMode(str, Enum):
    AUTO = "auto"
    ASSISTED = "assisted"
    MANUAL = "manual"


class ApplicantInfo(BaseModel):
    full_name: str = Field(default="", max_length=200)
    email: str = Field(default="", max_length=MAX_LEN_EMAIL)
    phone: str = Field(default="", max_length=MAX_LEN_PHONE)
    location: str = Field(default="", max_length=MAX_LEN_LOCATION)
    linkedin_url: str = Field(default="", max_length=MAX_LEN_LOCATION)
    additional_answers_json: str = Field(default="", max_length=MAX_LEN_ADDITIONAL_ANSWERS)


class ReviewConflict(Exception):
    """A review decision does not match the review that waits for one."""


class DecisionAck(TypedDict):
    job_id: int
    review_id: str
    revision: int
    decision: str
    accepted_at: str


class ApplicationEngine:
    """Fills one form at a time and records what became of it."""

    def __init__(self, daily_limit: int | None = None) -> None:
        self._daily_limit = daily_limit
        self._recorder = ApplicationRecorder()
        self._attempts: dict[int, Attempt] = {}
        # A client that lost the answer to its decision gets the same answer again.
        self._decisions: OrderedDict[tuple[int, str], tuple[tuple[object, ...], DecisionAck]] = (
            OrderedDict())
        # Held while JobPilot works on a form: never two at once.
        self._form_lock = asyncio.Lock()

    # ── The owner's signals ──────────────────────────────────────────────────

    def decide(
        self, job_id: int, *, review_id: str, revision: int,
        decision: Literal["approve", "cancel"], fields: dict[str, str], idempotency_key: str,
    ) -> DecisionAck:
        """Apply one decision to the review that waits for it.

        It must name the current snapshot; a premature, stale or already decided review raises
        :class:`ReviewConflict`. Corrections may only name fields of that snapshot.
        """
        fingerprint = (review_id, revision, decision, tuple(sorted(fields.items())))
        saved = self._decisions.get((job_id, idempotency_key))
        if saved is not None:
            if saved[0] != fingerprint:
                raise ReviewConflict(
                    "This idempotency key was already used for a different decision.")
            return saved[1]
        attempt = self._attempts.get(job_id)
        if attempt is None or attempt.review is None:
            raise ReviewConflict(
                "No review is awaiting a decision for this job (not ready, or already decided).")
        review = attempt.review
        if (review["review_id"], review["revision"]) != (review_id, revision):
            raise ReviewConflict(
                "This review is out of date; reload it and review the current values.")
        match decision:
            case "approve":
                shown = review["filled_fields"]
                if unknown := sorted(set(fields) - set(shown)):
                    raise ReviewConflict(f"Unknown review field(s): {', '.join(unknown[:5])}.")
                attempt.approve({k: v for k, v in fields.items() if shown[k] != v})
            case "cancel":
                attempt.stop()
            case _:
                assert_never(decision)
        ack = DecisionAck(job_id=job_id, review_id=review_id, revision=revision,
                          decision=decision, accepted_at=utc_now().isoformat())
        self._decisions[(job_id, idempotency_key)] = (fingerprint, ack)
        while len(self._decisions) > 256:
            self._decisions.popitem(last=False)
        return ack

    def reservation_for(self, job_id: int) -> int | None:
        """The daily-limit place of the attempt that runs now for *job_id*."""
        attempt = self._attempts.get(job_id)
        return attempt.reservation if attempt else None

    def get_pending_review(self, job_id: int) -> ReviewSnapshot | None:
        attempt = self._attempts.get(job_id)
        return attempt.review if attempt else None

    def signal_cancel(self, job_id: int) -> None:
        if (attempt := self._attempts.get(job_id)) is not None:
            attempt.stop()

    @property
    def busy(self) -> bool:
        """Whether an attempt runs now, also one that waits for its turn."""
        return bool(self._attempts)

    # ── One attempt ──────────────────────────────────────────────────────────

    async def _pace(
        self, apply_url: str, *, cancel: asyncio.Event | None = None, exclude: int | None = None
    ) -> None:
        """Space the forms the way a person would; the times come from the database.

        Waits the short gap between two sites. A longer one would keep the owner's click
        hanging for minutes, so it is refused with the time from which it works.
        """
        async with AsyncSessionLocal() as db:
            start, blocked = await prepare.next_start(
                db, prepare.host_of(apply_url), exclude=exclude)
        wait = (start - naive_utc_now()).total_seconds()
        # The gap between two sites is somewhat longer with autopilot on.
        if wait > max(settings.OTHER_HOST_GAP_SECONDS, 0) * (1 + autopilot.SITE_GAP_SPREAD):
            at = start.replace(tzinfo=timezone.utc).astimezone().strftime("%d/%m %H:%M")
            raise prepare.Refused(
                f"This site asked for a CAPTCHA or refused the page. JobPilot waits until {at}."
                if blocked else
                f"The next form on this site can start at {at}. "
                "Use Prepare: JobPilot then waits for you.")
        if wait > 0:
            logger.info("Pacing: next form in %.0f s", wait)
            try:
                await asyncio.wait_for((cancel or asyncio.Event()).wait(), wait)
            except asyncio.TimeoutError:
                return
            raise prepare.Refused("Cancelled by user.")

    async def apply(
        self,
        job_match_id: int,
        mode: ApplyMode,
        db: AsyncSession,
        apply_url: str = "",
        applicant: ApplicantInfo | None = None,
        cv_pdf: Path | None = None,
        letter_pdf: Path | None = None,
        request_id: int | None = None,
        unattended: bool = False,
    ) -> ApplicationResult:
        """Apply to the job of *job_match_id*.

        *unattended*: autopilot sends the form when its checks allow it; nobody reviews it.
        *request_id*: the prepare request this form belongs to. Without one, a form that
        JobPilot fills gets its own, so that pace and waiting tabs count it too.
        """
        applicant = applicant or ApplicantInfo()

        def refused(message: str) -> ApplicationResult:
            return ApplicationResult(status=RESULT_CANCELLED, method=mode.value, message=message)

        # One job can be reached through two matches; it must not be applied to twice.
        key = await self._job_key(db, job_match_id)
        if job_match_id in self._attempts or any(
                other.job_key == key for other in self._attempts.values()):
            return refused(f"Job {job_match_id} already has an application in progress.")
        attempt = self._attempts[job_match_id] = Attempt(job_match_id, key)
        try:
            if mode is ApplyMode.MANUAL:  # JobPilot only opens the link: no form, no pace.
                await prepare.check_start(job_match_id, apply_url, fills=False)
                return await self._recorded(
                    db, attempt, open_for_owner(apply_url, cv_pdf, letter_pdf))
            if self._form_lock.locked():
                return refused("JobPilot is filling another form. Use Prepare: "
                               "this job then waits its turn.")
            async with self._form_lock:
                await prepare.check_start(job_match_id, apply_url)
                await self._pace(apply_url, cancel=attempt.cancel, exclude=request_id)
                # The owner may have applied during the wait.
                await prepare.check_start(job_match_id, apply_url)
                guard = (
                    DailyLimitGuard(db=db, limit=self._daily_limit)
                    if self._daily_limit is not None else await DailyLimitGuard.from_settings(db))
                reserved = attempt.reservation = await guard.reserve_slot(
                    job_match_id=job_match_id, method=mode.value)
                try:
                    request_id = await prepare.begin(
                        job_match_id, apply_url, request_id, reserved)
                except Exception as exc:
                    await self._recorder.release_reserved_slot(
                        db, reserved, reason=f"The form was not started: {exc}")
                    raise
                result = await self._recorded(db, attempt, await self._fill(
                    attempt, mode, apply_url, applicant, cv_pdf, letter_pdf, request_id,
                    unattended))
                if request_id is not None:
                    await prepare.finish(request_id, result.status, result.message)
                return result
        except (prepare.Refused, DailyLimitExceeded) as exc:
            return refused(str(exc))
        finally:
            del self._attempts[job_match_id]

    async def _fill(
        self, attempt: Attempt, mode: ApplyMode, apply_url: str, applicant: ApplicantInfo,
        cv_pdf: Path | None, letter_pdf: Path | None, request_id: int | None, unattended: bool,
    ) -> ApplicationResult:
        """Let the form driver work. It says itself when a send cannot be excluded."""
        from backend.applier.harness.runner import harness_apply

        def failed(message: str, url: str = "") -> ApplicationResult:
            return ApplicationResult(
                status=RESULT_FAILED, method=mode.value, message=message, next_action_url=url)

        url = sanitize_url(apply_url)
        if not may_automate(url):
            return failed(owner_message(url))
        try:
            result = await harness_apply(
                mode="auto" if mode is ApplyMode.AUTO else "assisted", apply_url=url,
                job_id=attempt.match_id, applicant=applicant, cv_pdf=cv_pdf,
                letter_pdf=letter_pdf, attempt=attempt, request_id=request_id,
                unattended=unattended)
        except Exception as exc:
            # The driver answers for every stop itself. Nobody knows what came before this one.
            logger.exception("The form driver stopped")
            return ApplicationResult(
                status=RESULT_NEEDS_VERIFICATION, method=mode.value, next_action_url=url,
                message=f"JobPilot stopped: {type(exc).__name__}. Look on the job site whether "
                "the application was sent before applying again.")
        return result or failed(NO_FORM_MODEL, url)

    async def _recorded(
        self, db: AsyncSession, attempt: Attempt, result: ApplicationResult
    ) -> ApplicationResult:
        """Write the outcome down, or give the place of today back when nothing was sent."""
        reserved = attempt.reservation
        if result.status in {RESULT_CANCELLED, RESULT_FAILED} and not result.maybe_sent:
            await self._release(db, reserved, result.message)
            return result
        try:
            await self._recorder.record(
                db=db, job_match_id=attempt.match_id, result_status=result.status,
                result_method=result.method, result_message=result.message or None,
                reserved_app_id=reserved, evidence=result.evidence)
            return result
        except Exception as exc:
            logger.exception("The result %s could not be recorded", result.status)
            # A send that may have happened keeps its place: a retry could send it twice.
            if result.maybe_sent:
                message = (
                    "Application may have been submitted to the remote site, but recording it "
                    f"locally failed: {exc}. Check the job site before applying again.")
            else:
                await self._release(db, reserved, f"The result could not be recorded: {exc}")
                message = ("JobPilot sent nothing, and recording this attempt locally failed: "
                           f"{exc}. You can try again.")
            await note_write_failed(db, reserved, message)
            return ApplicationResult(
                status=RESULT_NEEDS_VERIFICATION if result.maybe_sent else RESULT_FAILED,
                method=result.method, message=message)

    async def _release(self, db: AsyncSession, reserved: int | None, reason: str) -> None:
        if reserved is not None:
            try:
                await self._recorder.release_reserved_slot(db, reserved, reason=reason)
            except Exception:  # noqa: BLE001 - logged there; the outcome itself stands
                pass

    @staticmethod
    async def _job_key(db: AsyncSession, job_match_id: int) -> JobKey:
        from backend.models.job import JobMatch

        job_id = (await db.execute(
            select(JobMatch.job_id).where(JobMatch.id == job_match_id))).scalar_one_or_none()
        # A match that is not in the database stands for itself.
        return ("job", job_id) if job_id else ("match", job_match_id)


__all__ = [
    "ApplicantInfo", "ApplicationEngine", "ApplicationResult", "ApplyMode", "ReviewConflict",
]
