"""One search run on request: the owner's own sites, then a CV for the best new matches.

Started by POST /api/queue/refresh. The job boards are not searched here: the same request tops
up the paced search plan (``backend/scraping/plan.py``), which the scheduler works through.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.ws import broadcast_status
from backend.api.ws_models import Status
from backend.applier.daily_limit import DailyLimitGuard
from backend.applier.follow_up import scan_overdue
from backend.config import DATA_DIR
from backend.database import AsyncSessionLocal
from backend.defaults import CONCURRENCY_LLM, MIN_JOB_SKILLS_FOR_FIT_ENGINE
from backend.latex.artifacts import (
    ArtifactError,
    resolve_base_source,
    validate_document,
)
from backend.latex.pipeline import CVPipeline, TailoredCV, as_document, job_folder
from backend.latex.regeneration import additional_context
from backend.matching.cv_parser import CVParser
from backend.matching.fit_engine import FitAssessment, FitEngine
from backend.matching.gazetteer import Gazetteer
from backend.matching.job_skills import extract_job_skills
from backend.matching.matcher import load_matcher
from backend.matching.prefs import SearchPrefs, load_prefs
from backend.matching.scorer import PROVISIONAL_MIN_CHARS
from backend.models.document import TailoredDocument
from backend.models.job import Job, JobMatch, JobSource
from backend.models.schemas import RawJob
from backend.models.user import UserProfile
from backend.monitor.store import ALERT_PENDING, ingest, raw_to_details, write_lock
from backend.scraping import custom_sites, ways
from backend.scraping.budget import BudgetWait
from backend.scraping.deduplicator import dedup_key
from backend.scraping.plan import PacedSearch
from backend.scraping.source_health import SourceHealthTracker

logger = logging.getLogger(__name__)

# The owner acted on these: they take no CV.
_ACTED_ON = ("applied", "skipped", "applying", "rejected")

SiteJobs = list[tuple[JobSource, list[RawJob]]]


@dataclass(frozen=True)
class PreviewMatch:
    """A match that a run would store."""

    title: str
    company: str
    score: float
    location: str


@dataclass(frozen=True)
class CVSource:
    """What a CV is made from."""

    path: Path
    context: str  # the owner's own notes, for the writing model
    changed_at: datetime  # naive UTC: a CV made before this is out of date


def _plural(count: int, word: str, ending: str = "s") -> str:
    return f"{count} {word}{ending * (count != 1)}"


class BatchRunner:
    """Runs one search at a time and remembers its last status for clients that reconnect."""

    def __init__(
        self, cv_pipeline: CVPipeline, health: SourceHealthTracker, plan: PacedSearch | None = None
    ) -> None:
        self._cv_pipeline = cv_pipeline
        self._health = health
        self._plan = plan  # only for the closing status text
        self.running = False
        self.last_status: Status | None = None

    async def _tell(self, message: str, progress: float) -> None:
        self.last_status = Status(message=message, progress=progress)
        await broadcast_status(message, progress=progress)

    async def run_batch(self, dry_run: bool = False) -> list[PreviewMatch] | None:
        """Run once. ``dry_run`` only searches and scores: it returns what would be matched
        and writes nothing. The search itself can still call the browser agent's model."""
        if self.running:
            logger.warning("Batch already running — ignoring duplicate trigger")
            return None
        self.running, self.last_status = True, None
        try:
            return await (self._preview() if dry_run else self._run())
        except Exception as exc:
            logger.error("Batch failed: %s", exc, exc_info=True)
            await self._tell(f"Batch failed: {exc}", progress=-1.0)
            return None
        finally:
            self.running = False

    async def _search(self, prefs: SearchPrefs) -> SiteJobs:
        async with AsyncSessionLocal() as db:
            sources = list(await db.scalars(select(JobSource).where(
                JobSource.enabled, JobSource.type.in_(["lab_url", "custom"]), JobSource.url != "")))
            # The search plan has the sites that JobPilot learnt. The browser agent keeps the rest.
            sources = [source for source in sources if ways.way_of(source) is None]
        await self._tell("Searching for jobs…", progress=0.05)
        found = await custom_sites.search_all(sources, prefs, self._health)
        count = sum(len(jobs) for _, jobs in found)
        await self._tell(
            f"Found {_plural(count, 'job')} on the custom sites — ranking…", progress=0.35)
        return found

    async def _visit_new_sites(self, plan: PacedSearch) -> None:
        """A site that nobody visited yet gets its first visit: then the plan can search it."""
        async with AsyncSessionLocal() as db:
            new = [source.id for source in await db.scalars(select(JobSource).where(
                JobSource.enabled, JobSource.type.in_(["lab_url", "custom"]), JobSource.url != ""))
                if ways.visit_of(source.config) is None]
        for source_id in new:
            await self._tell("Visiting a new site for the first time…", progress=0.02)
            try:
                await plan.first_visit(source_id)
            except BudgetWait:
                continue  # another site of the same host was visited a moment ago
            except Exception:  # one site does not stop the run
                logger.exception("The first visit to site %s failed", source_id)

    async def _preview(self) -> list[PreviewMatch]:
        async with AsyncSessionLocal() as db:
            prefs, matcher = await load_prefs(db), await load_matcher(db)
        best: dict[str, PreviewMatch] = {}
        for _source, jobs in await self._search(prefs):
            for job in jobs:
                result = matcher.explain(raw_to_details(job), prefs.filters)
                if result.passed_filters and result.score >= prefs.filters.min_score:
                    best[dedup_key(job.company, job.title, job.location)] = PreviewMatch(
                        job.title, job.company, round(result.score), job.location)
        preview = sorted(best.values(), key=lambda match: match.score, reverse=True)
        await self._tell(
            f"Preview ready — {len(preview)} match(es) (nothing saved)", progress=1.0)
        return preview

    async def _run(self) -> None:
        try:
            logger.info("Batch follow-up scan: %d event(s) created", await scan_overdue())
        except Exception as exc:  # noqa: BLE001 - a reminder must not stop the search
            logger.warning("Follow-up scan failed at batch start: %s", exc, exc_info=True)
        async with AsyncSessionLocal() as db:
            prefs = await load_prefs(db)
        if self._plan is not None:
            await self._visit_new_sites(self._plan)
        found = await self._search(prefs)
        new, ids = await _store(found, prefs)
        ready, failed = await self._make_cvs(ids, prefs)
        summary = (
            f"Custom sites: {_plural(sum(len(jobs) for _, jobs in found), 'job')} found, "
            f"{_plural(new, 'new match', 'es')}, {len(ids) - new} already in the queue, "
            f"{_plural(ready, 'CV')} ready"
        )
        if failed:
            summary += f", {_plural(failed, 'CV')} failed"
        if self._plan is not None:
            try:
                text = (await self._plan.status()).text
                summary += ". " + text[:1].upper() + text[1:].rstrip(".")
            except Exception:  # the jobs are stored: the run did not fail
                logger.exception("The state of the search plan could not be read")
        await self._tell(summary + ".", progress=1.0)

    async def _make_cvs(self, match_ids: list[int], prefs: SearchPrefs) -> tuple[int, int]:
        """A CV for the best matches, as many as applications are left today.
        Returns (how many matches have one now, how many failed)."""
        async with AsyncSessionLocal() as db:
            source = await _cv_source(db)
            if source is None:
                logger.warning("No base CV path configured — skipping CV pre-generation")
                return 0, 0
            left = await (await DailyLimitGuard.from_settings(db)).remaining_today()
            # A card with no description was scored on its title alone and can outrank real
            # postings: it takes no CV slot, and there is no text to tailor a CV to.
            rows = [(match, job) for match, job in await _matches(db, match_ids)
                    if len((job.description or "").strip()) >= PROVISIONAL_MIN_CHARS]
            fits = _assess(source, rows, prefs)
            for match, _job in rows:
                if fit := fits.get(match.id):
                    match.gap_severity, match.ats_score = fit.severity, fit.simulated_ats_score
                    match.fit_assessment_json = fit.to_dict()
            await db.commit()
            rows = rows[:left]
            kept = await _tailored_already(db, [m.id for m, _ in rows], source) \
                if prefs.tailoring else set[int]()
        todo = [(match, job) for match, job in rows if match.id not in kept]
        how = ("Generating tailored CVs" if prefs.tailoring else "Compiling base CVs")
        await self._tell(f"{how} for {_plural(len(todo), 'match', 'es')}…", progress=0.65)
        run, slots = uuid.uuid4().hex[:12], asyncio.Semaphore(CONCURRENCY_LLM)

        async def make(match: JobMatch, job: Job) -> bool:
            async with slots:
                await broadcast_status(f"Generating CV: {job.title[:40]}…", progress=0.66)
                try:
                    document = as_document(match.id, await self._one_cv(
                        match, job, source, fits.get(match.id), prefs, run))
                    async with AsyncSessionLocal() as db:
                        db.add(document)
                        await db.commit()
                except Exception as exc:  # noqa: BLE001 - one CV must not stop the others
                    logger.error("CV generation failed for match_id=%d: %s", match.id, exc)
                    return False
            return True

        made = await asyncio.gather(*(make(match, job) for match, job in todo))
        return sum(made) + len(kept), len(made) - sum(made)

    async def _one_cv(
        self, match: JobMatch, job: Job, source: CVSource, fit: FitAssessment | None,
        prefs: SearchPrefs, run: str,
    ) -> TailoredCV:
        folder = job_folder(DATA_DIR, "cvs", match.id, job.title, run)
        if not prefs.tailoring or (fit is not None and not fit.should_modify):
            return TailoredCV(
                folder / "cv.tex", await self._cv_pipeline.compile_base_cv(source.path, folder))
        return await self._cv_pipeline.generate_tailored_cv(
            base_cv_path=source.path, job=raw_to_details(job), output_dir=folder,
            additional_context=source.context, fit_assessment=fit)


async def _store(found: SiteJobs, prefs: SearchPrefs) -> tuple[int, list[int]]:
    """Store the jobs and their matches. Returns (new matches, every waiting match of a job
    that was found, also from an earlier run), for the CVs."""
    new, jobs = 0, set[int]()
    async with write_lock(), AsyncSessionLocal() as db:
        matcher = await load_matcher(db)
        for source, raw in found:
            row = await db.get(JobSource, source.id)
            if row is None:
                continue  # removed meanwhile
            stored = await ingest(db, row, raw, prefs, matcher,
                                  floor=prefs.filters.min_score, all_known=True)
            for match, _job in stored.matches:
                match.criteria_hash = ALERT_PENDING  # the shortlist may alert on it
            new += len(stored.matches)
            jobs |= set(await db.scalars(select(Job.id).where(Job.dedup_hash.in_(
                {dedup_key(r.company, r.title, r.location) for r in raw}))))
        waiting = await db.scalars(select(JobMatch.id).where(
            JobMatch.job_id.in_(jobs), JobMatch.status.not_in(_ACTED_ON)))
        ids = list(waiting)
        await db.commit()
    return new, ids


async def _matches(db: AsyncSession, ids: list[int]) -> list[tuple[JobMatch, Job]]:
    """These matches with their jobs, the best first."""
    rows = await db.execute(
        select(JobMatch, Job).join(Job, Job.id == JobMatch.job_id)
        .where(JobMatch.id.in_(ids)).order_by(JobMatch.score.desc(), JobMatch.id))
    return [(match, job) for match, job in rows]


async def _cv_source(db: AsyncSession) -> CVSource | None:
    profile = (await db.scalars(select(UserProfile).limit(1))).first()
    path = resolve_base_source(
        profile.base_cv_path if profile else None, DATA_DIR, "*.tex")
    if path is None:
        return None
    changed = datetime.fromtimestamp(path.stat().st_mtime, UTC).replace(tzinfo=None)
    if profile is not None and profile.updated_at:  # another CV path or other notes
        changed = max(changed, profile.updated_at.replace(tzinfo=None))
    return CVSource(path, additional_context(profile), changed)


def _assess(
    source: CVSource, rows: list[tuple[JobMatch, Job]], prefs: SearchPrefs
) -> dict[int, FitAssessment]:
    """How well the CV fits each job. None for a posting that names too few skills."""
    # The owner's keywords extend the gazetteer, as they do for the match score.
    gaz = Gazetteer.load(prefs.filters.keywords)
    profile = CVParser().build_profile(source.path.read_text(encoding="utf-8"), gaz)
    fits: dict[int, FitAssessment] = {}
    for match, job in rows:
        skills = extract_job_skills(job.title, job.description or "", gaz)
        if len(skills) >= MIN_JOB_SKILLS_FOR_FIT_ENGINE:
            try:
                fits[match.id] = FitEngine().assess(skills, profile, gaz, prefs.sensitivity)
            except Exception:  # one bad posting must not end the run
                logger.exception("The fit of match %d could not be assessed", match.id)
    return fits


async def _tailored_already(
    db: AsyncSession, match_ids: list[int], source: CVSource
) -> set[int]:
    """Matches whose newest CV is tailored, intact, and newer than what it is made from."""
    docs = await db.scalars(
        select(TailoredDocument)
        .where(TailoredDocument.job_match_id.in_(match_ids), TailoredDocument.doc_type == "cv")
        .order_by(TailoredDocument.id))
    newest = {doc.job_match_id: doc for doc in docs}
    return {mid for mid, doc in newest.items()
            if doc.diff_json and doc.created_at >= source.changed_at and _intact(doc, mid)}


def _intact(doc: TailoredDocument, match_id: int) -> bool:
    try:
        validate_document(
            doc, match_id=match_id, doc_type="cv", data_dir=DATA_DIR)
    except ArtifactError:
        return False
    return True


__all__ = ["BatchRunner", "PreviewMatch"]
