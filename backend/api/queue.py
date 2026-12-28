"""Routes for the match queue and the batch search."""

from __future__ import annotations

import logging
from datetime import date, datetime
from typing import Literal, Optional

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select

from backend.api.deps import DBSession
from backend.api.ws_models import Status
from backend.models.job import Job, JobMatch
from backend.scraping import boards
from backend.scraping.budget import BudgetWait
from backend.scraping.scrapling_fetcher import SiteBlocked
from backend.security.sanitizer import sanitize_url
from backend.utils.time import naive_utc_now

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/queue", tags=["queue"], redirect_slashes=False)


# ─── Response schemas ─────────────────────────────────────────────────────────


class QueueJobOut(BaseModel):
    id: int
    title: str
    company: str
    location: Optional[str] = None
    country: Optional[str] = None
    salary_min: Optional[float] = None
    salary_max: Optional[float] = None
    description: Optional[str] = None
    url: str
    apply_url: str = ""
    apply_method: str = ""
    posted_at: Optional[datetime] = None

    model_config = ConfigDict(from_attributes=True)


class QueueMatchOut(BaseModel):
    id: int  # match ID — matches frontend's match.id
    job_id: int
    score: float
    provisional: bool = False  # scored on the title alone
    location_unverified: bool = False  # passed a country filter without proof
    status: str
    batch_date: Optional[date] = None
    matched_at: datetime
    triage: str | None = None
    triage_reason: str | None = None
    triage_quote: str | None = None
    triage_missing: list[str] | None = None
    triage_model: str | None = None
    owner_label: str | None = None
    pre_score: float | None = None  # title-only rank, while the posting has no text
    job: QueueJobOut  # nested — matches frontend's match.job.title etc.


class QueueOut(BaseModel):
    matches: list[QueueMatchOut]
    total: int


class PlanOut(BaseModel):
    """Where the paced board search stands (``backend/scraping/plan.py#PlanStatus``)."""

    waiting: int = 0
    done: int = 0
    failed: int = 0
    found: int = 0
    new: int = 0
    to_read: int = 0
    read_today: int = 0
    next_at: Optional[datetime] = None  # UTC, without a zone
    text: str = ""


class BatchStatusOut(BaseModel):
    running: bool
    last_status: Optional[Status] = None
    plan: Optional[PlanOut] = None


class RefreshResponse(BaseModel):
    status: Literal["started"]
    message: str
    plan: Optional[PlanOut] = None


class PreviewMatchOut(BaseModel):
    """One previewed match — mirrors the dry-run preview dict from BatchRunner."""

    title: str
    company: str
    score: float
    location: str = ""


class PreviewResponse(BaseModel):
    status: Literal["preview"]
    matches: list[PreviewMatchOut]
    total: int
    note: str = ""


class MatchStatusUpdateOut(BaseModel):
    match_id: int
    status: Literal["new", "skipped", "applying", "applied", "rejected"]


class EnrichmentResponse(BaseModel):
    status: Literal["enriched", "no_change"]
    description: str


# ─── Routes ───────────────────────────────────────────────────────────────────


@router.get("", response_model=QueueOut)
async def get_queue(db: DBSession):
    """Return all pending matches (status='new'), newest batch first."""
    stmt = (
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
    result = await db.execute(stmt)
    rows = result.all()

    matches = [_match_out(match, job) for match, job in rows]

    return QueueOut(matches=matches, total=len(matches))


async def _plan_out(request: Request) -> PlanOut | None:
    plan = getattr(request.app.state, "search_plan", None)
    if plan is None:
        return None
    try:
        status = await plan.status()
    except Exception:  # noqa: BLE001 - the status must not fail the route
        logger.warning("Search plan status failed", exc_info=True)
        return None
    return PlanOut(
        waiting=status.waiting, done=status.done, failed=status.failed,
        found=status.found, new=status.new,
        to_read=status.to_read, read_today=status.read_today, next_at=status.next_at,
        text=status.text,
    )


@router.get("/status", response_model=BatchStatusOut)
async def get_batch_status(request: Request) -> BatchStatusOut:
    """Return the batch running state, the last progress message and the board search plan.

    ``last_status`` is the newest message of the batch run or of the plan. ``plan`` says
    what the board search found, what is new, what waits and until when.
    """
    runner = getattr(request.app.state, "batch_runner", None)
    plan = getattr(request.app.state, "search_plan", None)
    out = await _plan_out(request)
    if runner is None:
        return BatchStatusOut(running=False, last_status=None, plan=out)
    last = runner.last_status
    if not runner.running and plan is not None and plan.last_status is not None:
        last = plan.last_status  # the plan goes on after the run
    return BatchStatusOut(running=runner.running, last_status=last, plan=out)


@router.get("/source-health")
async def get_source_health(request: Request):
    """Return per-source scrape health (in-memory, lives with the orchestrator).

    Each entry is a dict with ``source``, ``status`` (one of ``healthy``,
    ``degraded``, ``down``, ``unknown``), ``last_outcome``, ``last_attempt_at``,
    ``last_success_at``, ``consecutive_failures``, ``last_error``,
    ``last_job_count``, ``total_attempts``, ``total_jobs``, and ``history``
    (rolling window of the last 5 outcomes).

    Empty list when no scrape has run since process start.
    """
    orchestrator = getattr(request.app.state, "scraping_orchestrator", None)
    if orchestrator is None:
        return {"sources": []}
    tracker = getattr(orchestrator, "source_health", None)
    if tracker is None:
        return {"sources": []}
    return {"sources": tracker.snapshot()}


@router.post("/refresh", response_model=RefreshResponse | PreviewResponse)
async def refresh_queue(
    request: Request,
    db: DBSession,  # noqa: ARG001
    dry_run: bool = Query(False),
) -> RefreshResponse | PreviewResponse:
    """Start a search, or add to the one under way. Returns at once.

    The job boards: the searches (keyword x place, per board) are queued in the search
    plan. The scheduler sends them one by one, inside each site's request budget, so this
    request itself sends nothing to a board, and a second request while searches still
    wait adds none. The custom sites and the CV step run now, in a background task, unless
    such a run is already under way.

    ``dry_run=true``: searches the custom sites INLINE and returns
    ``{"status": "preview", "matches": [...], "total": N}``. It writes nothing, queues no
    board search and tailors no CV. It can still run the browser agent on the custom sites.
    """
    import asyncio

    runner = getattr(request.app.state, "batch_runner", None)
    if runner is None:
        raise HTTPException(status_code=503, detail="Batch runner not available")
    plan = getattr(request.app.state, "search_plan", None)

    if dry_run:
        if runner.running:
            raise HTTPException(status_code=409, detail="A search is already in progress")
        preview = await runner.run_batch(dry_run=True)
        matches = [PreviewMatchOut(**m) for m in (preview or [])]
        note = "" if plan is None else (
            "The preview covers the custom sites. The job boards are searched one request "
            "at a time by the search plan, which a preview does not start."
        )
        return PreviewResponse(status="preview", matches=matches, total=len(matches), note=note)

    out = None
    if plan is not None:
        await plan.top_up()
        out = await _plan_out(request)
    if runner.running:
        if out is None:
            raise HTTPException(status_code=409, detail="A search is already in progress")
        return RefreshResponse(
            status="started", plan=out,
            message="A run is in progress. " + out.text[:1].upper() + out.text[1:],
        )

    async def _run():
        try:
            await runner.run_batch()
        except Exception as exc:
            logger.error("Batch run error: %s", exc)

    asyncio.create_task(_run())
    message = "Job search triggered in background"
    if out is not None:
        message = out.text[:1].upper() + out.text[1:]
    return RefreshResponse(status="started", message=message, plan=out)


@router.get("/{match_id}", response_model=QueueMatchOut)
async def get_match(match_id: int, db: DBSession):
    """Return a single match with its nested job."""
    stmt = select(JobMatch, Job).join(Job, Job.id == JobMatch.job_id).where(JobMatch.id == match_id)
    row = (await db.execute(stmt)).first()
    if row is None:
        raise HTTPException(status_code=404, detail=f"Match {match_id} not found")
    match, job = row
    return _match_out(match, job)


def _match_out(match: JobMatch, job: Job) -> QueueMatchOut:
    return QueueMatchOut(
        id=match.id,
        job_id=job.id,
        score=match.score,
        provisional=match.provisional,
        location_unverified=match.location_unverified,
        status=match.status,
        batch_date=match.batch_date,
        matched_at=match.matched_at,
        triage=match.triage,
        triage_reason=match.triage_reason,
        triage_quote=match.triage_quote,
        triage_missing=match.triage_missing,
        triage_model=match.triage_model,
        owner_label=match.owner_label,
        pre_score=match.pre_score if match.provisional else None,
        job=QueueJobOut(
            id=job.id,
            title=job.title,
            company=job.company,
            location=job.location,
            country=job.country,
            salary_min=job.salary_min,
            salary_max=job.salary_max,
            description=job.description,
            url=job.url,
            apply_url=job.apply_url or job.url or "",
            apply_method=job.apply_method or "",
            posted_at=job.posted_at,
        ),
    )


@router.patch("/{match_id}/skip", response_model=MatchStatusUpdateOut)
async def skip_match(match_id: int, db: DBSession) -> MatchStatusUpdateOut:
    """Mark a queue match as skipped."""
    stmt = select(JobMatch).where(JobMatch.id == match_id)
    match = (await db.execute(stmt)).scalar_one_or_none()
    if match is None:
        raise HTTPException(status_code=404, detail=f"Match {match_id} not found")
    match.status = "skipped"
    await db.commit()
    return MatchStatusUpdateOut(match_id=match_id, status="skipped")


class StatusUpdate(BaseModel):
    status: Literal["new", "skipped", "applying", "applied", "rejected"]


@router.patch("/{match_id}/status", response_model=MatchStatusUpdateOut)
async def update_match_status(
    match_id: int, body: StatusUpdate, db: DBSession
) -> MatchStatusUpdateOut:
    """Update the status of a queue match (new, skipped, applying, applied).

    Pydantic enforces the allowed-status vocabulary at request-validation
    time, so any out-of-range value returns 422 before reaching the handler.
    """
    stmt = select(JobMatch).where(JobMatch.id == match_id)
    match = (await db.execute(stmt)).scalar_one_or_none()
    if match is None:
        raise HTTPException(status_code=404, detail=f"Match {match_id} not found")
    match.status = body.status
    await db.commit()
    return MatchStatusUpdateOut(match_id=match_id, status=body.status)


@router.post("/{match_id}/enrich-description", response_model=EnrichmentResponse)
async def enrich_job_description(
    match_id: int, db: DBSession, request: Request
) -> EnrichmentResponse:
    """Read the full job description from the posting's page, on the owner's request.

    One signed-out request, inside the site's request budget, which the search plan
    shares: when the site may not be asked now the answer is 429 with ``Retry-After``.
    A page whose structure is known is read in code; else the writing model extracts
    the description.
    """
    stmt = select(JobMatch, Job).join(Job, Job.id == JobMatch.job_id).where(JobMatch.id == match_id)
    row = (await db.execute(stmt)).first()
    if row is None:
        raise HTTPException(status_code=404, detail=f"Match {match_id} not found")

    match, job = row

    url = sanitize_url(job.url or "")
    if not url:
        raise HTTPException(status_code=422, detail="Job has no URL to fetch description from")

    plan = getattr(request.app.state, "search_plan", None)
    fetcher = getattr(plan, "fetcher", None)
    if fetcher is None:
        llm_client = getattr(request.app.state, "llm", None)
        if llm_client is None:
            raise HTTPException(status_code=503, detail="LLM client not available")
        from backend.scraping.scrapling_fetcher import ScraplingFetcher

        fetcher = ScraplingFetcher(llm_client)

    try:
        site = boards.site_of(url)
        html = await fetcher.fetch_page(url, site=site or "", kind="enrich")
        if not html:
            raise HTTPException(status_code=502, detail="Could not fetch job page")
        description = await fetcher.read_posting(html, site)

        if description and len(description) > 50:
            job.description = description.strip()
            match.enriched_at = naive_utc_now()
            from backend.matching.matcher import load_matcher
            from backend.monitor import poller

            # The score with the text; the shortlist then judges the match.
            poller.rescore_match(
                match, job, await load_matcher(db), await poller._load_filters(db)
            )
            await db.commit()
            logger.info(
                "Enriched description for job_id=%d (%d chars)", job.id, len(job.description)
            )
            return EnrichmentResponse(status="enriched", description=job.description)
        else:
            return EnrichmentResponse(status="no_change", description=job.description or "")

    except HTTPException:
        raise
    except BudgetWait as exc:
        seconds = max(1, int(exc.seconds))
        raise HTTPException(
            status_code=429,
            detail=(
                f"{exc.host} may not be asked now ({exc.reason}). Try again in "
                f"{max(1, round(seconds / 60))} min, or open the posting yourself."
            ),
            headers={"Retry-After": str(seconds)},
        )
    except SiteBlocked as exc:
        raise HTTPException(status_code=502, detail=f"{exc}. Open the posting yourself.")
    except Exception:
        logger.warning("Failed to enrich description for match_id=%d", match_id, exc_info=True)
        raise HTTPException(status_code=502, detail="Enrichment failed")
