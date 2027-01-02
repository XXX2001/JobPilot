# pyright: basic
"""The FastAPI application: startup, middleware, routers, health and static files."""

from __future__ import annotations

import asyncio
import logging
import platform
import shutil
import tomllib
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from functools import partial
from typing import Literal

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sqlalchemy import select
from starlette.responses import Response as StarletteResponse
from starlette.staticfiles import NotModifiedResponse
from starlette.types import Scope

from backend import database
from backend.api import (
    analytics,
    answers,
    applications,
    applications_export,
    apply,
    autopilot,
    browser,
    correspondence,
    cv_upload,
    documents,
    form_model,
    gmail,
    gmail_auth,
    handover,
    job_site_accounts,
    jobs,
    monitor,
    queue,
    shortlist,
    sites,
    today,
    usage,
    ws,
)
from backend.api import prepare as prepare_api
from backend.api import settings as api_settings
from backend.api.access import SESSION_COOKIE, AccessBoundary, load_or_create_secret
from backend.applier import follow_up, prepare, recorder
from backend.applier.engine import ApplicationEngine
from backend.applier.harness import form_config
from backend.config import DATA_DIR, PROJECT_ROOT, settings
from backend.defaults import CONCURRENCY_LLM
from backend.gmail.auth import GmailTokenManager
from backend.gmail.mailbox_tracking import TICK_SECONDS, mailbox_tick
from backend.gmail.sync import sync_account
from backend.latex import regeneration
from backend.latex.applicator import CVApplicator
from backend.latex.compiler import LaTeXCompilationError
from backend.latex.pipeline import CVPipeline, LetterPipeline
from backend.llm import factory
from backend.llm.base import LLMCallFailed, LLMJSONError, LLMRateLimitError
from backend.llm.cv_editor import CVEditor
from backend.llm.cv_modifier import CVModifier
from backend.llm.job_analyzer import JobAnalyzer
from backend.logging_config import configure_logging
from backend.models.gmail import GmailCredential
from backend.models.job import JobSource
from backend.monitor.poller import monitor_tick, rescore_stale
from backend.monitor.shortlist import shortlist_tick
from backend.scheduler.batch_runner import BatchRunner
from backend.scraping.chrome_reader import ChromePostings
from backend.scraping.plan import PacedSearch
from backend.scraping.scrapling_fetcher import ScraplingFetcher
from backend.scraping.source_health import SourceHealthTracker
from backend.utils.loop_guard import loop_guard

logger = logging.getLogger("jobpilot")

# pyproject.toml is the one place of the version. It is beside the code, also in the container.
VERSION: str = tomllib.loads(
    (PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]

_DATA_FOLDERS = ("cvs", "letters", "templates", "browser_sessions", "browser_profiles", "logs")


class HealthOut(BaseModel):
    status: Literal["ok", "degraded"]
    version: str
    timestamp: datetime
    db: Literal["ok", "error"]
    tectonic: bool
    llm_key_set: bool
    tectonic_hint: str | None = None
    db_error_code: str | None = None
    monitor_enabled: bool = False
    last_poll_ok_at: datetime | None = None
    form_model_ok: bool | None = None
    form_model_error: str | None = None


async def _run_gmail_poll() -> None:
    """Sync every enabled Gmail account. One that fails does not stop the others."""
    async with database.AsyncSessionLocal() as session:
        emails = list(await session.scalars(
            select(GmailCredential.email_address).where(GmailCredential.enabled.is_(True))))
    for email in emails:
        try:
            await sync_account(app.state.gmail_token_manager, email)
        except Exception:
            logger.exception("Gmail poll failed for %s", email)


def _check_configuration() -> None:
    """Only the credentials that the chosen providers need are required."""
    if problems := settings.validate_runtime_config():
        raise RuntimeError(
            "Invalid LLM provider configuration: " + "; ".join(problems) + ". Run the setup script "
            "(scripts/setup.sh or scripts/setup.ps1) or edit .env — defaults and examples are in "
            ".env.example.")
    for problem in settings.validate_browser_llm_config():
        logger.warning("%s: no browser agent for the custom sites", problem)


async def _prepare_database() -> None:
    """Bring the schema to its head and resolve what a crash left. A failure ends the startup:
    a half-migrated schema corrupts data, and an unresolved reservation would let a job that
    was possibly sent be applied to again."""
    await database.init_db()
    async with database.AsyncSessionLocal() as session:
        try:
            await rescore_stale(session, after_save=False)
        except Exception:
            logger.exception("Rescoring stored matches failed (non-fatal)")
            await session.rollback()
    async with database.AsyncSessionLocal() as session:
        await recorder.sweep_stale_pending(session)
        await prepare.mark_interrupted(session)


def _build_services(app: FastAPI) -> None:
    """The long-lived objects, on ``app.state`` for the routes."""
    writer = factory.writing_client()
    fetcher = ScraplingFetcher(llm_client=writer)
    state = app.state
    state.llm = writer
    state.cv_pipeline = CVPipeline(
        job_analyzer=JobAnalyzer(client=writer), cv_modifier=CVModifier(client=writer),
        cv_applicator=CVApplicator())
    state.letter_pipeline = LetterPipeline(cv_editor=CVEditor(client=writer))
    state.operation_tasks = set[asyncio.Task[None]]()
    state.operation_slots = asyncio.Semaphore(CONCURRENCY_LLM)
    state.apply_engine = ApplicationEngine()
    state.source_health = SourceHealthTracker()
    state.search_plan = PacedSearch(fetcher, state.source_health, ChromePostings(app))
    state.batch_runner = BatchRunner(state.cv_pipeline, state.source_health, state.search_plan)
    state.gmail_token_manager = GmailTokenManager()


def _periodic_jobs(app: FastAPI) -> dict[str, tuple[Callable[[], Awaitable[object]], float]]:
    """What runs every so many seconds."""
    jobs: dict[str, tuple[Callable[[], Awaitable[object]], float]] = {
        "gmail_poll": (_run_gmail_poll, max(1, settings.GMAIL_POLL_INTERVAL_MINUTES) * 60),
        # Looks often, reads rarely: only when the owner switched it on and a read is due.
        "mailbox_poll": (mailbox_tick, TICK_SECONDS),
        # Also without the monitor: it judges new matches once the owner has saved criteria.
        "shortlist_tick": (shortlist_tick, settings.SHORTLIST_TICK_SECONDS),
        "prepare_tick": (prepare.prepare_tick, settings.PREPARE_TICK_SECONDS),
    }
    if settings.MONITOR_ENABLED:
        jobs["monitor_tick"] = (
            partial(monitor_tick, app.state.search_plan.readings), settings.MONITOR_TICK_SECONDS)
    if settings.SCRAPLING_ENABLED:
        # At most one request per site and tick. Sends nothing until a search was asked for.
        jobs["search_tick"] = (app.state.search_plan.tick, settings.SEARCH_TICK_SECONDS)
    return jobs


def _start_scheduler(app: FastAPI) -> None:
    scheduler = app.state.scheduler = AsyncIOScheduler()
    for job_id, (job, seconds) in _periodic_jobs(app).items():
        scheduler.add_job(job, "interval", seconds=max(1, int(seconds)), id=job_id,
                          max_instances=1, coalesce=True)
    scheduler.start()
    logger.info("Periodic jobs: %s", ", ".join(job.id for job in scheduler.get_jobs()))


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    configure_logging(DATA_DIR, settings.jobpilot_log_level)
    for name in _DATA_FOLDERS:
        (DATA_DIR / name).mkdir(parents=True, exist_ok=True)
    await _prepare_database()
    _check_configuration()
    _build_services(app)
    await regeneration.resume_pending(app)
    try:
        await follow_up.scan_overdue()
    except Exception:
        logger.exception("The follow-up scan failed at startup (non-fatal)")
    _start_scheduler(app)
    async with loop_guard():
        yield
    app.state.scheduler.shutdown(wait=False)
    await regeneration.cancel_all(app)  # they stay 'running' and are resumed at the next start


app = FastAPI(lifespan=lifespan, redirect_slashes=False, version=VERSION)


def _names(value: str) -> list[str]:
    return [name.strip() for name in value.split(",") if name.strip()]


_allowed_origins = _names(settings.jobpilot_allowed_origins)
_session_secret = load_or_create_secret(DATA_DIR)
# Host, origin and session boundary for commands and the WebSocket.
app.add_middleware(
    AccessBoundary,
    allowed_origins=_allowed_origins,
    extra_hosts=_names(settings.jobpilot_allowed_hosts),
    secret=_session_secret,
)
# Added last, so it is outermost: the boundary's 401/403 answers get CORS headers too,
# and a page of an allowed origin can read them and renew its session.
app.add_middleware(
    CORSMiddleware,
    allow_origins=_allowed_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/api/session", include_in_schema=False)
async def establish_session() -> Response:
    """Give this browser the local session cookie. Same-site only; never in a URL."""
    resp = JSONResponse({"ok": True})
    resp.set_cookie(SESSION_COOKIE, _session_secret, httponly=True, samesite="strict", path="/")
    return resp


for _router in (
    jobs.router, queue.router, today.router, shortlist.router, answers.router, form_model.router,
    prepare_api.router, autopilot.router, usage.router, handover.router, handover.phone,
    applications_export.router,  # first, so that /export is not taken for an application ID
    applications.router, apply.router, documents.router, api_settings.router, cv_upload.router,
    sites.router, job_site_accounts.router, analytics.router,
    gmail_auth.router, gmail.router, correspondence.router, monitor.router, browser.router,
    ws.router,
):
    app.include_router(_router)


async def form_model_health() -> tuple[bool | None, str | None]:
    """(whether the form model can be used, what is missing). Contacts no model server: this
    probe runs on a timer and must not wake another computer."""
    try:
        config = await form_config.load_form_config()
    except Exception:  # noqa: BLE001 - a health answer must come
        logger.warning("Health-check form settings failed", exc_info=True)
        return False, "settings_unreadable"
    if config.mode == "off":
        return None, None
    if config.mode == "claude":
        return (True, None) if shutil.which("claude") else (False, "claude_not_found")
    # "auto" starts with the local model, so it needs one as well.
    return (True, None) if config.url and config.model else (False, "local_model_not_set")


async def _last_poll_at() -> datetime | None:
    """When a monitored source last answered. Raises when the database does not."""
    async with database.AsyncSessionLocal() as session:
        sources = await session.execute(select(JobSource.config, JobSource.last_scraped_at))
        polls = [polled for config, polled in sources if polled and "adapter" in (config or {})]
    last = max(polls, default=None)
    return last.replace(tzinfo=UTC) if last else None


@app.get("/api/health", response_model=HealthOut)
async def health(response: Response) -> HealthOut:
    """Liveness probe: 503 when the database does not answer. What else is missing is only told.
    Exception text never leaves the server."""
    name = "tectonic.exe" if platform.system() == "Windows" else "tectonic"
    tectonic = (PROJECT_ROOT / "bin" / name).exists() or shutil.which("tectonic") is not None
    out = HealthOut(
        status="ok", db="ok", version=VERSION, timestamp=datetime.now(UTC),
        tectonic=tectonic, llm_key_set=settings.writing_model_available(),
        tectonic_hint=None if tectonic else (
            "Tectonic not found. Run: uv run python scripts/download_tectonic.py"),
        monitor_enabled=settings.MONITOR_ENABLED,
    )
    try:
        out.last_poll_ok_at = await _last_poll_at()
    except Exception:  # noqa: BLE001 - a health answer must come
        logger.warning("Health-check DB ping failed", exc_info=True)
        response.status_code = 503
        out.status, out.db, out.db_error_code = "degraded", "error", "db_unreachable"
        return out
    out.form_model_ok, out.form_model_error = await form_model_health()
    return out


# ── Errors, as JSON that the screens can show ──


def _error(status: int, text: str, code: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": text, "code": code})


@app.exception_handler(LaTeXCompilationError)
async def _latex_error(_request: Request, exc: Exception) -> JSONResponse:
    logger.warning("LaTeX compilation error: %s", exc, exc_info=True)
    return _error(422, "LaTeX compilation failed", "latex_compile_error")


@app.exception_handler(LLMJSONError)
async def _llm_json_error(_request: Request, exc: Exception) -> JSONResponse:
    logger.warning("LLM JSON error: %s", exc)
    return _error(500, "LLM response validation failed", "llm_json_error")


@app.exception_handler(LLMRateLimitError)
async def _llm_rate_limit(_request: Request, exc: Exception) -> JSONResponse:
    logger.warning("LLM rate limit: %s", exc)
    return _error(429, "LLM rate limit reached — please try again shortly", "rate_limit")


@app.exception_handler(LLMCallFailed)
async def _llm_call_failed(_request: Request, exc: Exception) -> JSONResponse:
    """The adapter's message says what to do and holds no secret, so it is shown."""
    logger.warning("LLM call failed: %s", exc)
    return _error(502, str(exc) or "LLM request failed", "llm_unreachable")


@app.exception_handler(Exception)
async def _unhandled(request: Request, exc: Exception) -> JSONResponse:
    logger.error("Unhandled exception on %s %s: %s", request.method, request.url.path, exc,
                 exc_info=True)
    return _error(500, "Internal server error", "internal_error")


class SPAStaticFiles(StaticFiles):
    """The built frontend; index.html for every path that is not a file."""

    async def get_response(self, path: str, scope: Scope) -> StarletteResponse:
        try:
            response = await super().get_response(path, scope)
        except Exception:  # noqa: BLE001 - client-side routing
            response = await super().get_response("index.html", scope)
        # Files with a hash in their name never change; the browser asks again for the rest.
        if "/_app/immutable/" in path:
            response.headers["cache-control"] = "public, max-age=31536000, immutable"
        elif not isinstance(response, NotModifiedResponse):
            response.headers["cache-control"] = "no-cache"
        return response


_frontend = PROJECT_ROOT / "frontend" / "build"
if _frontend.exists():
    app.mount("/", SPAStaticFiles(directory=str(_frontend), html=True), name="static")
else:
    logger.warning("Frontend build not found at %s — run 'npm run build' in frontend/", _frontend)
