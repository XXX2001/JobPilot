"""The FastAPI application: startup, middleware, routers, health and static files."""

import logging
import platform
import shutil
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any, Literal

from fastapi import FastAPI, Request, Response  # type: ignore
from fastapi.middleware.cors import CORSMiddleware  # type: ignore
from fastapi.responses import JSONResponse  # type: ignore
from fastapi.staticfiles import StaticFiles  # type: ignore
from pydantic import BaseModel  # type: ignore
from sqlalchemy import text  # type: ignore
from starlette.staticfiles import NotModifiedResponse  # type: ignore

from backend.config import DATA_DIR, PROJECT_ROOT, settings
from backend.logging_config import configure_logging

# Importable at module level so tests can patch backend.main.GmailSyncWorker.
# Wrapped in try/except to keep import resilient in trimmed-down test/CLI envs.
try:
    from backend.gmail.sync import GmailSyncWorker  # noqa: F401
except Exception:
    GmailSyncWorker = None  # type: ignore[assignment]


# ─── Health response schema (OBS-03) ──────────────────────────────────────────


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

logger = logging.getLogger("jobpilot")


class _UnavailableWritingClient:
    """Keep services wired at startup; generation reports the missing writer."""

    async def generate_text(self, prompt, *, response_mime_type=None, response_schema=None):
        from backend.llm.base import LLMCallFailed

        raise LLMCallFailed("no writing model")

    async def generate_json(self, prompt, schema):
        from backend.llm.base import LLMCallFailed

        raise LLMCallFailed("no writing model")


async def _run_gmail_poll() -> None:
    """Cron entrypoint — iterate enabled credentials, run sync for each."""
    from sqlalchemy import select

    from backend.database import AsyncSessionLocal
    from backend.models.gmail import GmailCredential

    if GmailSyncWorker is None:
        return
    token_mgr = getattr(app.state, "gmail_token_manager", None)
    worker = GmailSyncWorker(token_manager=token_mgr)  # type: ignore[arg-type]
    async with AsyncSessionLocal() as session:
        rows = (await session.execute(
            select(GmailCredential).where(GmailCredential.enabled.is_(True))
        )).scalars().all()
        emails = [r.email_address for r in rows]
    for email in emails:
        try:
            await worker.sync_now(email)
        except Exception:
            logger.exception("Gmail poll failed for %s", email)


def _add_periodic(scheduler, job_id: str, load) -> None:
    """Add the job that *load* returns with its seconds. A failure leaves the other jobs."""
    try:
        job, seconds = load()
        scheduler.add_job(job, "interval", seconds=max(1, int(seconds)), id=job_id,
                          max_instances=1, coalesce=True)
    except Exception:
        logger.warning("Could not schedule the periodic job %s", job_id, exc_info=True)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup: wire JSON logging FIRST (honors JOBPILOT_LOG_LEVEL + writes
    # to <DATA_DIR>/logs/jobpilot.log) so every subsequent log line is
    # structured.
    configure_logging(data_dir=DATA_DIR)

    logger.info("Starting JobPilot application")

    # Ensure data subdirectories exist
    data_dirs = [
        DATA_DIR / "cvs",
        DATA_DIR / "letters",
        DATA_DIR / "templates",
        DATA_DIR / "browser_sessions",
        DATA_DIR / "browser_profiles",
        DATA_DIR / "logs",
    ]
    for d in data_dirs:
        d.mkdir(parents=True, exist_ok=True)

    # Bring the schema to the Alembic head. W02 / F20: a migration failure is
    # fatal — serving routes against a half-migrated schema corrupts data.
    from backend import database

    try:
        await database.init_db()
    except Exception:
        logger.exception("Database migration failed — aborting startup")
        raise
    logger.info("Database initialized")

    # Matches scored on another CV, keywords or skill list — or by the scorer before
    # the gazetteer (NULL basis) — are stale. Non-fatal: the old scores still rank.
    try:
        from backend.monitor.poller import rescore_stale

        async with database.AsyncSessionLocal() as session:
            await rescore_stale(session, after_save=False)
    except Exception:
        logger.exception("Rescoring stored matches failed (non-fatal)")

    # Reservations left ``pending`` by a crash/restart: nothing is running them
    # any more. Fatal on failure — serving with them unresolved would let a
    # possibly-submitted job be applied to again.
    from backend.applier.prepare import mark_interrupted
    from backend.applier.recorder import sweep_stale_pending

    async with database.AsyncSessionLocal() as session:
        await sweep_stale_pending(session)
        await mark_interrupted(session)

    # ── Validate provider configuration (fail-fast, provider-aware) ───────
    # Only the credentials the *chosen* providers need are required, so a
    # local-model setup never demands a Google key. See Settings.validate_runtime_config.
    _config_problems = settings.validate_runtime_config()
    if _config_problems:
        logger.error("LLM provider configuration is incomplete:")
        for _p in _config_problems:
            logger.error("  • %s", _p)
        raise RuntimeError(
            "Invalid LLM provider configuration (see errors above). "
            "Run the setup script (scripts/setup.sh or scripts/setup.ps1) "
            "or edit .env — defaults and examples are in .env.example."
        )
    for _p in settings.validate_browser_llm_config():
        logger.warning("%s — Tier 2 disabled", _p)
    # ── Instantiate singletons ────────────────────────────────────────────
    try:
        from backend.applier.engine import ApplicationEngine
        from backend.latex.applicator import CVApplicator
        from backend.latex.pipeline import CVPipeline, LetterPipeline
        from backend.llm.cv_editor import CVEditor
        from backend.llm.cv_modifier import CVModifier
        from backend.llm.job_analyzer import JobAnalyzer
        from backend.matching.fit_engine import FitEngine
        from backend.scheduler.batch_runner import BatchRunner
        from backend.scraping.adaptive_scraper import AdaptiveScraper
        from backend.scraping.deduplicator import JobDeduplicator
        from backend.scraping.orchestrator import ScrapingOrchestrator
        from backend.scraping.scrapling_fetcher import ScraplingFetcher
        from backend.scraping.session_manager import BrowserSessionManager

        from backend.llm.factory import make_llm_client, resolve_llm_provider
        if resolve_llm_provider() == "none":
            logger.warning("no writing model — generation is unavailable")
            gen_client = _UnavailableWritingClient()
        else:
            gen_client = make_llm_client()
        cv_editor = CVEditor(client=gen_client)
        cv_pipeline = CVPipeline(
            job_analyzer=JobAnalyzer(client=gen_client),
            cv_modifier=CVModifier(client=gen_client),
            cv_applicator=CVApplicator(),
        )
        letter_pipeline = LetterPipeline(cv_editor=cv_editor)
        dedup = JobDeduplicator()
        adaptive = AdaptiveScraper()
        session_mgr = BrowserSessionManager()
        scrapling = ScraplingFetcher(llm_client=gen_client) if settings.SCRAPLING_ENABLED else None
        orchestrator = ScrapingOrchestrator(
            adaptive_scraper=adaptive,
            session_mgr=session_mgr,
            deduplicator=dedup,
            scrapling_fetcher=scrapling,
        )

        apply_engine = ApplicationEngine()  # W11: limit read from settings per reservation

        # DB factory for the batch runner (creates a new session each call)
        from backend.database import AsyncSessionLocal

        # The job boards: one request at a time, inside each site's request budget.
        search_plan = None
        if scrapling is not None:
            from backend.scraping.chrome_reader import ChromePostings
            from backend.scraping.plan import PacedSearch

            # Posting pages of a site the owner allowed are read in the signed-in JobPilot
            # Chrome, while it runs and no form has it.
            search_plan = PacedSearch(
                scrapling, health=orchestrator.source_health, chrome=ChromePostings(app)
            )

        batch_runner = BatchRunner(
            scraper=orchestrator,
            matcher=None,  # loaded per batch from the owner's CV and keywords
            cv_pipeline=cv_pipeline,
            db_factory=AsyncSessionLocal,
            fit_engine=FitEngine(),
            plan=search_plan,
        )

        # Store on app.state for dependency injection
        app.state.llm = gen_client
        app.state.cv_pipeline = cv_pipeline
        app.state.letter_pipeline = letter_pipeline
        app.state.adaptive_scraper = adaptive
        app.state.session_manager = session_mgr
        app.state.scraping_orchestrator = orchestrator
        app.state.search_plan = search_plan
        app.state.apply_engine = apply_engine
        app.state.batch_runner = batch_runner

        logger.info("All singletons initialised")

        # W05: resume document operations accepted before a restart.
        from backend.latex.regeneration import resume_pending

        await resume_pending(app, AsyncSessionLocal)
    except Exception:
        # Fail-fast: a half-initialised app.state can boot a half-broken server
        # (no apply_engine, no batch_runner, no orchestrator) that returns 200
        # on /api/health and then 5xx on every real route. Surface the original
        # traceback and abort startup so the operator sees the failure.
        # (Re-opens deep-dive CRIT in
        # docs/reports/2026-05-23-codebase-deep-dive/01-app-shell-and-api.md.)
        logger.exception("Singleton init failed — aborting startup")
        raise

    # ── Scan for overdue follow-ups at startup ───────────────────────────
    try:
        from backend.applier.follow_up import scan_overdue

        _created = await scan_overdue()
        logger.info("Startup follow-up scan: %d event(s) created", _created)
    except Exception as _fu_exc:
        logger.warning(
            "follow_up.scan_overdue failed at startup (non-fatal): %s", _fu_exc, exc_info=True
        )

    # ── Wire WS client message routing ──────────────────────────────────
    try:
        from backend.api import ws as ws_module

        def _handle_login_done(msg: dict) -> None:
            site = msg.get("site", "")
            sm = getattr(app.state, "session_manager", None)
            if sm:
                sm.confirm_login(site)

        def _handle_login_cancel(msg: dict) -> None:
            site = msg.get("site", "")
            sm = getattr(app.state, "session_manager", None)
            if sm:
                sm.cancel_login(site)

        def _handle_cancel_apply(msg: dict) -> None:
            job_id = msg.get("job_id", -1)
            engine = getattr(app.state, "apply_engine", None)
            if engine:
                engine.signal_cancel(job_id)

        ws_module.manager.register_handler("login_done", _handle_login_done)
        ws_module.manager.register_handler("login_cancel", _handle_login_cancel)
        # W07: review approval + corrections are an acknowledged HTTP command
        # (POST /api/applications/{id}/review-decision); the unacknowledged
        # WS confirm_submit / patch_fields mutations are gone.
        ws_module.manager.register_handler("cancel_apply", _handle_cancel_apply)

    except Exception as exc:
        logger.warning("WS handler registration failed (non-fatal): %s", exc)

    # ── Gmail token manager singleton ────────────────────────────────────
    try:
        from backend.gmail.auth import GmailTokenManager

        app.state.gmail_token_manager = GmailTokenManager()
    except Exception as exc:
        logger.warning("GmailTokenManager init failed (non-fatal): %s", exc)

    # ── APScheduler: the periodic jobs ────────────────────────────────────
    try:
        from apscheduler.schedulers.asyncio import AsyncIOScheduler

        scheduler = AsyncIOScheduler()
        _add_periodic(scheduler, "gmail_poll", lambda: (
            _run_gmail_poll, max(1, int(settings.GMAIL_POLL_INTERVAL_MINUTES)) * 60))

        # Looks often, reads rarely: only when the owner switched it on and a read is due.
        def _mailbox():
            from backend.gmail.mailbox_tracking import TICK_SECONDS, mailbox_tick

            return mailbox_tick, TICK_SECONDS

        _add_periodic(scheduler, "mailbox_poll", _mailbox)
        if settings.MONITOR_ENABLED:
            def _monitor():
                from backend.monitor.poller import monitor_tick

                return monitor_tick, settings.MONITOR_TICK_SECONDS

            _add_periodic(scheduler, "monitor_tick", _monitor)

        # With or without the monitor: it judges new matches once the owner has saved
        # criteria. Before that it fetches nothing and asks no model.
        def _shortlist():
            from backend.monitor.shortlist import shortlist_tick

            return shortlist_tick, settings.SHORTLIST_TICK_SECONDS

        _add_periodic(scheduler, "shortlist_tick", _shortlist)

        # The paced board search: at most one request per site and tick, when the site's
        # request budget allows one. It sends nothing until a search was asked for.
        search_plan = getattr(app.state, "search_plan", None)
        if search_plan is not None:
            _add_periodic(scheduler, "search_tick", lambda: (
                search_plan.tick, settings.SEARCH_TICK_SECONDS))

        def _prepare():
            from backend.applier.prepare import prepare_tick

            return prepare_tick, settings.PREPARE_TICK_SECONDS

        _add_periodic(scheduler, "prepare_tick", _prepare)
        scheduler.start()
        app.state.scheduler = scheduler
        logger.info("Periodic jobs: %s", ", ".join(job.id for job in scheduler.get_jobs()))
    except Exception as exc:
        logger.warning("Could not start the scheduler: %s", exc, exc_info=True)

    yield

    # Shutdown
    logger.info("Shutting down JobPilot application")
    from backend.latex.regeneration import cancel_all

    await cancel_all(app)  # interrupted operations stay 'running' → resumed next start
    scheduler = getattr(app.state, "scheduler", None)
    if scheduler is not None:
        try:
            scheduler.shutdown(wait=False)
        except Exception:
            pass


app: Any = FastAPI(lifespan=lifespan, redirect_slashes=False)  # type: ignore[arg-type]

# CORS: restrict to configured origins. Default covers local dev hosts;
# production deployments override via JOBPILOT_ALLOWED_ORIGINS.
_allowed_origins = [o.strip() for o in settings.jobpilot_allowed_origins.split(",") if o.strip()]

# W07: Host / Origin / session boundary for commands and the WebSocket.
from backend.api.access import SESSION_COOKIE, AccessBoundary, load_or_create_secret  # noqa: E402

_session_secret = load_or_create_secret(DATA_DIR)
app.add_middleware(
    AccessBoundary,
    allowed_origins=_allowed_origins,
    extra_hosts=[h.strip() for h in settings.jobpilot_allowed_hosts.split(",") if h.strip()],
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
    """Give this browser the local session cookie (W07). Same-site only; never in a URL."""
    resp = JSONResponse({"ok": True})
    resp.set_cookie(SESSION_COOKIE, _session_secret, httponly=True, samesite="strict", path="/")
    return resp

# Include API routers (backend/api/*.py). A broken router must stop the startup.
try:
    import backend.api.analytics as analytics  # type: ignore
    import backend.api.applications as applications  # type: ignore
    import backend.api.browser as browser  # type: ignore
    import backend.api.applications_export as applications_export  # type: ignore
    import backend.api.documents as documents  # type: ignore
    import backend.api.correspondence as correspondence  # type: ignore
    import backend.api.gmail as gmail  # type: ignore
    import backend.api.gmail_auth as gmail_auth  # type: ignore
    import backend.api.jobs as jobs  # type: ignore
    import backend.api.monitor as monitor  # type: ignore
    import backend.api.queue as queue  # type: ignore
    import backend.api.settings as api_settings  # type: ignore
    import backend.api.shortlist as shortlist
    import backend.api.answers as answers
    import backend.api.autopilot as autopilot
    import backend.api.form_model as form_model
    import backend.api.handover as handover
    import backend.api.prepare as prepare
    import backend.api.today as today  # type: ignore
    import backend.api.usage as usage_api
    import backend.api.ws as ws  # type: ignore

    app.include_router(jobs.router)
    app.include_router(queue.router)
    app.include_router(today.router)
    app.include_router(shortlist.router)
    app.include_router(answers.router)
    app.include_router(form_model.router)
    app.include_router(prepare.router)
    app.include_router(autopilot.router)
    app.include_router(usage_api.router)
    app.include_router(handover.router)
    app.include_router(handover.phone)
    # Export router first so /export is not shadowed by /{id} on applications router
    app.include_router(applications_export.router)
    app.include_router(applications.router)
    app.include_router(documents.router)
    app.include_router(api_settings.router)
    app.include_router(analytics.router)
    app.include_router(gmail_auth.router)
    app.include_router(gmail.router)
    app.include_router(correspondence.router)
    app.include_router(monitor.router)
    app.include_router(browser.router)
    app.include_router(ws.router)
except Exception:
    logger.exception("An API router failed to load — aborting startup")
    raise


async def form_model_health() -> tuple[bool | None, str | None]:
    try:
        from backend.applier.harness.form_config import load_form_config

        config = await load_form_config()
        if config.mode == "off":
            return None, None
        # This timer probe must not contact a model server and wake another computer.
        local = bool(config.url and config.model)
        if config.mode == "claude":
            return (True, None) if shutil.which("claude") else (False, "claude_not_found")
        # "auto" starts with the local model, so it needs one as well.
        return (True, None) if local else (False, "local_model_not_set")
    except Exception:
        logger.warning("Health-check form settings failed", exc_info=True)
        return False, "settings_unreadable"


@app.get("/api/health", response_model=HealthOut)
async def health(response: Response) -> HealthOut:
    """Liveness/readiness probe — actually pings the DB (OBS-03).

    Returns 200 when everything's healthy; 503 when the DB ping fails so
    container/k8s health-checks can react. Exception text is never leaked
    in the response body (EH-05) — a short error code is returned instead
    and the full traceback is logged server-side.
    """
    # Tectonic check: cheap synchronous filesystem call — fine for a probe.
    tectonic_name = "tectonic.exe" if platform.system() == "Windows" else "tectonic"
    tectonic_bin = PROJECT_ROOT / "bin" / tectonic_name
    tectonic = tectonic_bin.exists() or shutil.which("tectonic") is not None

    llm_key_set = settings.llm_configured()

    # ── DB ping ────────────────────────────────────────────────────────────
    # Use the shared AsyncSessionLocal so we go through the existing pool
    # rather than spinning up a fresh engine on every probe.
    db_status: Literal["ok", "error"] = "ok"
    db_error_code: str | None = None
    last_poll_ok_at = None
    try:
        # Late import + module-level lookup so tests can monkeypatch
        # `backend.database.AsyncSessionLocal` to simulate DB failure.
        from sqlalchemy import select

        from backend import database as _db
        from backend.models.job import JobSource

        async with _db.AsyncSessionLocal() as session:
            result = await session.execute(text("SELECT 1"))
            value = result.scalar_one()
            if value != 1:
                raise RuntimeError(f"SELECT 1 returned {value!r}")
            sources = await session.execute(select(JobSource.config, JobSource.last_scraped_at))
            polls = [
                polled.replace(tzinfo=timezone.utc) if polled.tzinfo is None
                else polled.astimezone(timezone.utc)
                for config, polled in sources
                if isinstance(config, dict) and "adapter" in config and polled is not None
            ]
            last_poll_ok_at = max(polls, default=None)
    except Exception as exc:
        # Log full traceback server-side, surface only a short code (EH-05).
        logger.warning("Health-check DB ping failed: %s", exc, exc_info=True)
        db_status = "error"
        db_error_code = "db_unreachable"

    form_model_ok, form_model_error = (
        await form_model_health() if db_status == "ok" else (None, None)
    )

    # T9: conservative degradation — only DB failure flips overall status,
    # mirroring the pre-existing contract used by Docker / k8s probes. The
    # ``tectonic`` and ``llm_key_set`` booleans surface as advisory
    # component flags; downstream code paths handle their absence
    # gracefully (LaTeX routes return 422, LLM calls 5xx).
    overall_status: Literal["ok", "degraded"] = "ok" if db_status == "ok" else "degraded"
    if db_status == "error":
        # 503 lets orchestrators (k8s liveness, Docker healthcheck) react.
        response.status_code = 503

    tectonic_hint = (
        None
        if tectonic
        else "Tectonic not found. Run: uv run python scripts/download_tectonic.py"
    )

    return HealthOut(
        status=overall_status,
        version="0.1.0",
        timestamp=datetime.now(timezone.utc),
        db=db_status,
        tectonic=bool(tectonic),
        llm_key_set=bool(llm_key_set),
        tectonic_hint=tectonic_hint,
        db_error_code=db_error_code,
        monitor_enabled=bool(settings.MONITOR_ENABLED),
        last_poll_ok_at=last_poll_ok_at,
        form_model_ok=form_model_ok,
        form_model_error=form_model_error,
    )


# ── Global exception handlers ────────────────────────────────────────────────
try:
    from backend.latex.compiler import LaTeXCompilationError as _LaTeXErr
except ImportError:
    _LaTeXErr = None  # type: ignore[assignment,misc]

try:
    # Provider-neutral LLM exceptions (see backend/llm/base.py) — the handlers
    # cover every provider adapter.
    from backend.llm.base import LLMCallFailed as _LLMCallFailed
    from backend.llm.base import LLMJSONError as _LLMJSONErr
    from backend.llm.base import LLMRateLimitError as _LLMRateErr
except ImportError:
    _LLMCallFailed = None  # type: ignore[assignment,misc]
    _LLMJSONErr = None  # type: ignore[assignment,misc]
    _LLMRateErr = None  # type: ignore[assignment,misc]


if _LaTeXErr is not None:

    @app.exception_handler(_LaTeXErr)
    async def _latex_error_handler(request: Request, exc: Exception) -> JSONResponse:
        logger.warning("LaTeX compilation error: %s", exc, exc_info=True)
        return JSONResponse(
            status_code=422,
            content={"error": "LaTeX compilation failed", "code": "latex_compile_error"},
        )


if _LLMJSONErr is not None:

    @app.exception_handler(_LLMJSONErr)
    async def _llm_json_error_handler(request: Request, exc: Exception) -> JSONResponse:
        logger.warning("LLM JSON error: %s", exc)
        return JSONResponse(
            status_code=500,
            content={"error": "LLM response validation failed", "code": "llm_json_error"},
        )


if _LLMRateErr is not None:

    @app.exception_handler(_LLMRateErr)
    async def _llm_rate_limit_handler(request: Request, exc: Exception) -> JSONResponse:
        logger.warning("LLM rate limit: %s", exc)
        return JSONResponse(
            status_code=429,
            content={
                "error": "LLM rate limit reached — please try again shortly",
                "code": "rate_limit",
            },
        )


if _LLMCallFailed is not None:

    @app.exception_handler(_LLMCallFailed)
    async def _llm_call_failed_handler(request: Request, exc: Exception) -> JSONResponse:
        # The adapter already builds an actionable, secret-free message
        # (timeout → raise LLM_TIMEOUT_SECONDS/disable thinking; connection →
        # check the endpoint). Surface it so the user can self-serve instead of
        # seeing a bare 500.
        logger.warning("LLM call failed: %s", exc)
        return JSONResponse(
            status_code=502,
            content={"error": str(exc) or "LLM request failed", "code": "llm_unreachable"},
        )


@app.exception_handler(Exception)
async def _generic_error_handler(request: Request, exc: Exception) -> JSONResponse:
    logger.error(
        "Unhandled exception on %s %s: %s",
        request.method,
        request.url.path,
        exc,
        exc_info=True,
    )
    return JSONResponse(
        status_code=500,
        content={"error": "Internal server error", "code": "internal_error"},
    )


# SPA fallback — serve index.html for any path not handled by the API
class SPAStaticFiles(StaticFiles):
    async def get_response(self, path: str, scope):
        try:
            response = await super().get_response(path, scope)
        except Exception:
            # Fall back to index.html for client-side routing
            response = await super().get_response("index.html", scope)

        # Immutable assets (hashed filenames) can be cached forever.
        # Everything else (index.html, fallback) must revalidate so the
        # browser always picks up new builds.
        if "/_app/immutable/" in path:
            response.headers["cache-control"] = "public, max-age=31536000, immutable"
        elif not isinstance(response, NotModifiedResponse):
            response.headers["cache-control"] = "no-cache"

        return response


# Serve frontend static files if built (don't crash if missing)
try:
    static_dir = PROJECT_ROOT / "frontend" / "build"
    if static_dir.exists():
        app.mount("/", SPAStaticFiles(directory=str(static_dir), html=True), name="static")
    else:
        logger.warning(
            "Frontend build not found at %s — run 'npm run build' in frontend/", static_dir
        )
except Exception as e:
    logger.warning("Could not mount static files: %s", e)
