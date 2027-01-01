"""Judge full postings outside discovery, then alert only on fresh apply decisions."""

from __future__ import annotations

import asyncio
import json
import logging
import random
import time
from dataclasses import dataclass
from datetime import timedelta
from urllib.parse import urlsplit

import httpx
from sqlalchemy import and_, func, or_, select

from backend.applier import autopilot
from backend.applier.harness.form_config import LOCAL_ONLY_HINT, load_form_config
from backend.database import AsyncSessionLocal
from backend.llm.base import LLMJSONError
from backend.llm.structured import NO_ANSWER, JSONModel
from backend.matching.matcher import load_matcher
from backend.matching.prefs import load_prefs
from backend.matching.scorer import PROVISIONAL_MIN_CHARS, passes_filters
from backend.models.job import Job, JobMatch, JobSource
from backend.models.user import UserProfile
from backend.monitor import form_models, title_gate
from backend.monitor.awake import stay_awake
from backend.monitor.judge import Verdict, criteria_hash, given, judge
from backend.monitor.notify import notify_new_match, notify_text
from backend.monitor.poller import CLOSED_REASON
from backend.monitor.profile_text import profile_text
from backend.monitor.store import ALERT_PENDING, raw_to_details, rescore_match, write_lock
from backend.scraping.sources import Config, SourceError
from backend.scraping.sources.ats import ATS_BOARDS, Detail, fetch_detail, posting_ref
from backend.utils.time import naive_utc_now

logger = logging.getLogger(__name__)
GAP_S = (1.0, 3.0)
FETCH_TRIES = 3  # then a stored text is judged without the open check
ALERT_WITHIN = timedelta(hours=24)


# ── What waits after a failure ──


@dataclass(frozen=True)
class _Wait:
    failures: int
    until: float  # monotonic


_backoff: dict[int, _Wait] = {}


def _failures(match_id: int) -> int:
    return _backoff[match_id].failures if match_id in _backoff else 0


def _defer(match_id: int) -> None:
    count = _failures(match_id) + 1
    _backoff[match_id] = _Wait(count, time.monotonic() + min(120 * 2 ** min(count - 1, 5), 3600))


@dataclass
class Outage:
    """No model answers."""

    since: float  # monotonic, as ``last``
    last: float
    ticks: int = 0
    alerted: bool = False


outage: Outage | None = None


def _answered() -> None:
    global outage
    outage = None


async def _failed_tick() -> None:
    """Count a tick without an answer; tell the owner once after an hour of them."""
    global outage
    now = time.monotonic()
    # Matches wait at most an hour before they are tried again: a longer silence means that
    # there was nothing to judge, not that no model answered.
    if outage is None or now - outage.last > 5400:
        outage = Outage(since=now, last=now)
    outage.last = now
    outage.ticks += 1
    if now - outage.since < 3600 or outage.ticks < 3 or outage.alerted:
        return
    try:
        local_only = (await load_form_config()).mode == "local"
        # Without a connection there is no model and no alert either: send it later.
        outage.alerted = await notify_text(
            "JobPilot", "New matches are waiting: no model has answered for an hour."
            + (f" {LOCAL_ONLY_HINT}" if local_only else ""), wait=True) is not False
    except Exception:  # noqa: BLE001 - the judgements go on without the alert
        logger.warning("Shortlist: outage alert failed", exc_info=True)


# ── The posting page ──


@dataclass(frozen=True)
class _Candidate:
    """A match to judge, as it was when the tick started."""

    match_id: int
    job: Job
    config: Config  # of the job's own source

    @property
    def own(self) -> bool:
        """The page is that of the job's own source: its text is the current one."""
        return bool(self.config.get("adapter") in ATS_BOARDS
                    and self.config.get("slug") and self.job.external_id)

    @property
    def ref(self) -> tuple[Config, str] | None:
        """(source, ID) of the public page that holds the full text."""
        if self.own and self.job.external_id:
            return self.config, self.job.external_id
        return posting_ref(self.job.apply_url) or posting_ref(self.job.url)


class _Pages:
    """Reads the public posting pages of one tick, one by one with a pause between them."""

    def __init__(self, client: httpx.AsyncClient) -> None:
        self._client = client
        self._asked = False
        self._blocked: set[object] = set()  # adapters that refused in this tick

    async def read(self, candidate: _Candidate) -> Detail | None:
        """The page, or None when the posting has none. Raises ``SourceError`` without answer."""
        if candidate.ref is None:
            return None
        config, _ = candidate.ref
        adapter = config["adapter"]
        if adapter in self._blocked:
            raise SourceError("blocked", "refused a moment ago")
        if self._asked:
            await asyncio.sleep(random.uniform(*GAP_S))
        self._asked = True
        try:
            return await fetch_detail(self._client, *candidate.ref)
        except SourceError as exc:
            if exc.kind == "blocked":
                self._blocked.add(adapter)
            logger.warning("Shortlist: posting detail unavailable (%s)", exc.kind)
            raise


def _close(match: JobMatch) -> None:
    match.triage, match.triage_reason = "closed", CLOSED_REASON
    match.triage_quote = match.triage_missing = match.triage_model = None
    match.triaged_at = match.criteria_hash = None


def _merge(job: Job, detail: Detail, own: bool) -> None:
    if detail.text and (own or len(detail.text) > len(job.description or "")):
        job.description = detail.text
    if detail.apply_url and (
        not job.apply_url or job.apply_url == job.url
        or urlsplit(job.apply_url).hostname == urlsplit(detail.apply_url).hostname
    ):
        job.apply_url = detail.apply_url


async def _save_detail(candidate: _Candidate, detail: Detail | None, failed: bool) -> Job | None:
    """Store what the page said. Returns the job when it can be judged now.

    Everything is read again after the request, so that concurrent changes of the owner and
    a longer text survive. A poll may also have moved the job to another posting meanwhile.
    """
    match_id, asked = candidate.match_id, candidate.job
    async with write_lock(), AsyncSessionLocal() as db:
        match = await db.get(JobMatch, match_id)
        job = await db.get(Job, match.job_id) if match and match.status == "new" else None
        if match is None or job is None or job.external_id != asked.external_id:
            return None
        if detail is not None and not detail.is_open and job.apply_url != asked.apply_url:
            return None
        if detail is not None and detail.is_open is False:
            source = await db.get(JobSource, job.source_id) if candidate.own else None
            if source is None or not source.fail_count:
                _close(match)
                await db.commit()
                _backoff.pop(match_id, None)
                return None
            detail, failed = None, True  # A board that moved answers "not found" for each job.
        if detail is not None:
            _merge(job, detail, candidate.own)
        rescore_match(match, job, await load_matcher(db), (await load_prefs(db)).filters)
        short = len((job.description or "").strip()) < PROVISIONAL_MIN_CHARS
        ready = not short
        if failed and (short or _failures(match_id) < FETCH_TRIES - 1):
            _defer(match_id)
            ready = False
        elif short:
            judged = match.triage == "title_only" and (match.triage_model or "").startswith(
                title_gate.MARK)
            if not judged:
                match.triage = "title_only"
                match.triage_reason = "Only the title is known. Open the posting to read it."
            _backoff.pop(match_id, None)
        await db.commit()
        return job if ready else None


# ── The verdict ──


def _posting(job: Job) -> str:
    """The facts of the card, then the text."""
    salary = job.salary_text or " - ".join(
        str(amount) for amount in (job.salary_min, job.salary_max) if amount is not None)
    facts = {"Location": job.location, "Country": job.country, "Salary": salary}
    lines = [f"{label}: {value}" for label, value in facts.items() if value]
    return "\n".join([*lines, job.description or ""])


@dataclass(frozen=True)
class _Judged:
    verdict: Verdict
    model: str


NoVerdict = LLMJSONError | TimeoutError  # no usable answer | no answer at all


async def _judge(
    models: list[JSONModel], job: Job, criteria: dict[str, object], profile: str
) -> _Judged | NoVerdict:
    """The answer of the first model that gives a usable one."""
    failure: NoVerdict = TimeoutError()
    for model in models:
        try:
            verdict = await judge(model, _posting(job), job.title, criteria, profile)
        except LLMJSONError as exc:
            failure = exc
        except NO_ANSWER:
            continue
        else:
            return _Judged(verdict, str(model.model).rsplit("/", 1)[-1])
    return failure


async def _save_verdict(match_id: int, judged: _Judged, digest: str, read: Job) -> None:
    async with write_lock(), AsyncSessionLocal() as db:
        match = await db.get(JobMatch, match_id)
        job = await db.get(Job, match.job_id) if match and match.status == "new" else None
        if match is None or job is None or (
            (job.external_id, job.title, job.description)
            != (read.external_id, read.title, read.description)
        ):
            return  # A poll put another posting or text here meanwhile: judge that one.
        verdict = judged.verdict
        alert = match.criteria_hash == ALERT_PENDING and verdict.decision == "apply" and (
            match.matched_at > naive_utc_now() - ALERT_WITHIN)
        match.triage, match.triage_reason = verdict.decision, verdict.reason
        match.triage_quote, match.triage_missing = verdict.quote, verdict.missing
        match.triage_model, match.triaged_at = judged.model, naive_utc_now()
        match.criteria_hash = digest
        source = await db.get(JobSource, job.source_id) if job.source_id else None
        alert = alert and passes_filters(raw_to_details(job), (await load_prefs(db)).filters)
        await db.commit()
    _backoff.pop(match_id, None)
    if alert:
        try:
            await notify_new_match(match, job, source.name if source else "")
        except Exception:  # noqa: BLE001 - the verdict is stored already
            logger.warning("Shortlist: new match alert failed", exc_info=True)


# ── One tick ──


async def _candidates(digest: str, limit: int) -> list[_Candidate]:
    """New matches that were not judged yet, or for other criteria; the newest first."""
    waiting = [mid for mid, wait in _backoff.items() if wait.until > time.monotonic()]
    async with AsyncSessionLocal() as db:
        rows = await db.execute(
            select(JobMatch.id, Job, JobSource.config).join(Job, Job.id == JobMatch.job_id)
            .outerjoin(JobSource, JobSource.id == Job.source_id)
            .where(JobMatch.status == "new", JobMatch.id.not_in(waiting), or_(
                JobMatch.triage.is_(None),
                and_(JobMatch.triage.in_(["apply", "maybe", "skip"]),
                     JobMatch.criteria_hash.is_distinct_from(digest)),
                and_(JobMatch.triage == "title_only",
                     func.length(func.trim(Job.description)) >= PROVISIONAL_MIN_CHARS),
            ))
            .order_by(func.coalesce(Job.posted_at, JobMatch.matched_at).desc(), JobMatch.id.desc())
            .limit(max(0, limit)))
        return [_Candidate(match_id, job, config or {}) for match_id, job, config in rows]


async def _models() -> list[JSONModel]:
    try:
        return await form_models.available()
    except Exception as exc:  # noqa: BLE001 - its text could name a private address
        logger.warning("Shortlist: model selection failed: %s", type(exc).__name__)
        return []


async def _tick(limit: int) -> None:
    async with AsyncSessionLocal() as db:
        prefs = await load_prefs(db)
        owner = (await db.scalars(select(UserProfile).limit(1))).first()
    digest = criteria_hash(prefs.criteria)
    candidates = await _candidates(digest, limit)
    if not candidates:
        return
    profile = profile_text(owner, prefs.filters.keywords)
    models: list[JSONModel] | None = None
    silent = False  # counted once per row of failures
    async with stay_awake("Reading new job postings"), httpx.AsyncClient(timeout=20) as client:
        pages = _Pages(client)
        for candidate in candidates:
            match_id = candidate.match_id
            try:
                detail, failed = None, False
                try:
                    detail = await pages.read(candidate)
                except SourceError:
                    failed = True
                job = await _save_detail(candidate, detail, failed)
                if job is None:
                    continue
                models = await _models() if models is None else models
                answer = await _judge(models, job, prefs.criteria, profile)
                if isinstance(answer, _Judged):
                    _answered()
                    silent = False
                    await _save_verdict(match_id, answer, digest, job)
                    continue
                if not silent:
                    await _failed_tick()
                    silent = True
                _defer(match_id)
                if models and isinstance(answer, TimeoutError):
                    break  # No model answers. Without any, the pages are still read.
            except Exception as exc:  # noqa: BLE001 - one damaged row must not stop the others
                logger.warning("Shortlist: match %d failed: %s", match_id, type(exc).__name__)
                _defer(match_id)


async def _search_text() -> str:
    """What the owner looks for, for the judgement of titles."""
    async with AsyncSessionLocal() as db:
        prefs = await load_prefs(db)
        owner = (await db.scalars(select(UserProfile).limit(1))).first()
    return (f"Criteria: {json.dumps(given(prefs.criteria), ensure_ascii=False)}\n"
            f"Wanted places: {', '.join(prefs.filters.locations)}\n"
            f"Profile: {profile_text(owner, prefs.filters.keywords)}")


async def shortlist_tick(limit: int = 5) -> None:
    """Judge new matches, once the owner has saved criteria: before that, nothing is
    fetched and no model is asked, with or without the monitor.

    At the level Off, only what a search found that the owner asked for since is judged.
    Failures stay retryable and never escape into the scheduler.
    """
    try:
        async with AsyncSessionLocal() as db:
            if await autopilot.asleep(db) or not (await load_prefs(db)).criteria:
                return
        try:
            await title_gate.run(_search_text)
        except Exception as exc:  # noqa: BLE001 - the text could hold the owner's data
            logger.warning("Shortlist: title gate failed: %s", type(exc).__name__)
        await _tick(limit)
    except Exception as exc:  # noqa: BLE001 - the text could hold the owner's data
        logger.warning("Shortlist: tick could not finish: %s", type(exc).__name__)
