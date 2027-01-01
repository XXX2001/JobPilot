"""Routes for the match queue and the batch search."""

from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, field_validator
from sqlalchemy import select

from backend.api.deps import DBSession, FoundMatch, MatchJob
from backend.api.ws_models import Status
from backend.models.job import Job, JobMatch
from backend.scheduler.batch_runner import BatchRunner
from backend.scraping import boards, readings
from backend.scraping.budget import BudgetWait
from backend.scraping.plan import PacedSearch
from backend.scraping.scrapling_fetcher import SiteBlocked
from backend.scraping.source_health import SourceHealth
from backend.security.sanitizer import sanitize_url

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/queue", tags=["queue"], redirect_slashes=False)

MatchStatus = Literal["new", "skipped", "applying", "applied", "rejected"]


class QueueJobOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    title: str
    company: str
    location: str | None = None
    country: str | None = None
    salary_min: float | None = None
    salary_max: float | None = None
    description: str | None = None
    url: str
    apply_url: str = ""
    apply_method: str = ""
    posted_at: datetime | None = None

    @field_validator("url", "apply_url", "apply_method", mode="before")
    @classmethod
    def _no_null(cls, value: str | None) -> str:
        return value or ""


class QueueMatchOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    job_id: int
    score: float
    provisional: bool = False  # scored on the title alone
    location_unverified: bool = False  # passed a country filter without proof
    status: str
    batch_date: date | None = None
    matched_at: datetime
    triage: str | None = None
    triage_reason: str | None = None
    triage_quote: str | None = None
    triage_missing: list[str] | None = None
    triage_model: str | None = None
    owner_label: str | None = None
    pre_score: float | None = None  # title-only rank, while the posting has no text
    job: QueueJobOut


class QueueOut(BaseModel):
    matches: list[QueueMatchOut]
    total: int


class PlanOut(BaseModel):
    """Where the paced board search stands (``backend/scraping/plan_status.py#PlanStatus``)."""

    model_config = ConfigDict(from_attributes=True)

    waiting: int = 0
    done: int = 0
    failed: int = 0
    found: int = 0
    new: int = 0
    to_read: int = 0
    read_today: int = 0
    next_at: datetime | None = None  # UTC, without a zone
    text: str = ""


class BatchStatusOut(BaseModel):
    running: bool
    last_status: Status | None = None
    plan: PlanOut | None = None


class RefreshResponse(BaseModel):
    status: Literal["started"]
    message: str
    plan: PlanOut | None = None


class PreviewMatchOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    title: str
    company: str
    score: float
    location: str = ""


class PreviewResponse(BaseModel):
    status: Literal["preview"]
    matches: list[PreviewMatchOut]
    total: int
    note: str = ""


class SourceHealthOut(BaseModel):
    sources: list[SourceHealth]


class StatusUpdate(BaseModel):
    status: MatchStatus


class MatchStatusUpdateOut(BaseModel):
    match_id: int
    status: MatchStatus


class EnrichmentResponse(BaseModel):
    status: Literal["enriched", "no_change"]
    description: str


def _match_out(match: JobMatch, job: Job) -> QueueMatchOut:
    shown = QueueJobOut.model_validate(job)
    shown.apply_url = shown.apply_url or shown.url
    columns = {name: getattr(match, name) for name in QueueMatchOut.model_fields if name != "job"}
    if not match.provisional:
        columns["pre_score"] = None
    return QueueMatchOut(**columns, job=shown)


@router.get("")
async def get_queue(db: DBSession) -> QueueOut:
    """Every match that waits (status 'new'), newest batch first."""
    rows = await db.execute(
        select(JobMatch, Job)
        .join(Job, Job.id == JobMatch.job_id)
        .where(JobMatch.status == "new")
        # A title-only score (a flat 50 or 40) says less than a scored posting; among
        # title-only matches the title rank gives the order.
        .order_by(
            JobMatch.batch_date.desc(), JobMatch.provisional, JobMatch.score.desc(),
            JobMatch.pre_score.is_(None), JobMatch.pre_score.desc(),
        )
    )
    matches = [_match_out(match, job) for match, job in rows]
    return QueueOut(matches=matches, total=len(matches))


@router.get("/status")
async def get_batch_status(request: Request) -> BatchStatusOut:
    """The newest message of the batch run or of the board search, and where the search stands."""
    runner: BatchRunner = request.app.state.batch_runner
    plan: PacedSearch = request.app.state.search_plan
    try:
        out = PlanOut.model_validate(await plan.status())
    except Exception:  # noqa: BLE001 - the state of the batch run is shown without it
        logger.warning("Search plan status failed", exc_info=True)
        out = None
    # The plan goes on after the run.
    last = runner.last_status if runner.running else plan.last_status or runner.last_status
    return BatchStatusOut(running=runner.running, last_status=last, plan=out)


@router.get("/source-health")
async def get_source_health(request: Request) -> SourceHealthOut:
    """How the last searches of each source ended, since the app started."""
    return SourceHealthOut(sources=request.app.state.source_health.snapshot())


_RUNS: set[asyncio.Task[object]] = set()  # asyncio keeps no reference of its own


@router.post("/refresh")
async def refresh_queue(
    request: Request, dry_run: bool = Query(False)
) -> RefreshResponse | PreviewResponse:
    """Start a search, or add to the one under way. Returns at once.

    The job boards: the searches (keyword x place, per board) are queued in the search
    plan. The scheduler sends them one by one, inside each site's request budget, so this
    request itself sends nothing to a board, and a second request while searches still
    wait adds none. The custom sites and the CV step run now, in a background task, unless
    such a run is already under way.

    ``dry_run=true`` searches the custom sites and returns what would be matched. It writes
    nothing, queues no board search and tailors no CV. It can still run the browser agent.
    """
    runner: BatchRunner = request.app.state.batch_runner
    if dry_run:
        if runner.running:
            raise HTTPException(status_code=409, detail="A search is already in progress")
        found = [PreviewMatchOut.model_validate(match)
                 for match in await runner.run_batch(dry_run=True) or []]
        return PreviewResponse(status="preview", matches=found, total=len(found), note=(
            "The preview covers the custom sites. The job boards are searched one request "
            "at a time by the search plan, which a preview does not start."))
    plan = PlanOut.model_validate(await request.app.state.search_plan.top_up())
    message = plan.text[:1].upper() + plan.text[1:]
    if runner.running:
        return RefreshResponse(
            status="started", plan=plan, message="A run is in progress. " + message)
    run = asyncio.create_task(runner.run_batch())
    _RUNS.add(run)
    run.add_done_callback(_RUNS.discard)
    return RefreshResponse(status="started", message=message, plan=plan)


@router.get("/{match_id}")
async def get_match(match: FoundMatch, job: MatchJob) -> QueueMatchOut:
    return _match_out(match, job)


@router.patch("/{match_id}/skip")
async def skip_match(match: FoundMatch, db: DBSession) -> MatchStatusUpdateOut:
    return await update_match_status(match, StatusUpdate(status="skipped"), db)


@router.patch("/{match_id}/status")
async def update_match_status(
    match: FoundMatch, body: StatusUpdate, db: DBSession
) -> MatchStatusUpdateOut:
    match.status = body.status
    await db.commit()
    return MatchStatusUpdateOut(match_id=match.id, status=body.status)


@router.post("/{match_id}/enrich-description")
async def enrich_job_description(
    match: FoundMatch, job: MatchJob, db: DBSession, request: Request
) -> EnrichmentResponse:
    """Read the full job description from the posting's page, on the owner's request.

    One signed-out request, inside the site's request budget, which the search plan
    shares: when the site may not be asked now the answer is 429 with ``Retry-After``.
    """
    url = sanitize_url(job.url or "")
    if not url:
        raise HTTPException(status_code=422, detail="Job has no URL to fetch description from")
    fetcher = request.app.state.search_plan.fetcher
    site, stored = boards.site_of(url), False
    try:
        html = await fetcher.fetch_page(url, site=site or "", kind="enrich")
        if html:
            text = await fetcher.read_posting(html, site)
            stored = await readings.save(match.id, text, tried=False, asked=True)
    except BudgetWait as exc:
        seconds = max(1, int(exc.seconds))
        raise HTTPException(
            status_code=429, headers={"Retry-After": str(seconds)},
            detail=(
                f"{exc.host} may not be asked now ({exc.reason}). Try again in "
                f"{max(1, round(seconds / 60))} min, or open the posting yourself."
            )) from exc
    except SiteBlocked as exc:
        raise HTTPException(
            status_code=502, detail=f"{exc}. Open the posting yourself.") from exc
    except Exception as exc:
        logger.warning("Failed to enrich description for match_id=%d", match.id, exc_info=True)
        raise HTTPException(status_code=502, detail="Enrichment failed") from exc
    if not html:
        raise HTTPException(status_code=502, detail="Could not fetch job page")
    await db.refresh(job)
    return EnrichmentResponse(
        status="enriched" if stored else "no_change", description=job.description or "")
