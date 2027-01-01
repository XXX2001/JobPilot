"""Autopilot: whether JobPilot may send without a review, when, and which jobs it picks.

There is one permission to press the button that sends. ``JOBPILOT_AUTO_SUBMIT_ENABLED`` gives it
for forms that the owner reviews first; autopilot gives it for the prepare queue without a review.
Autopilot is on when the owner confirmed it in Settings, or for one run with
``JOBPILOT_AUTOPILOT=true``, and it is not paused. The state is read again just before each click.
"""

from __future__ import annotations

import logging
import random
from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
from functools import cache
from pathlib import Path
from typing import Literal, cast

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from backend import database
from backend.applier import BLOCKS_NEW_ATTEMPT, STATUS_CANCELLED, STATUS_FAILED, STATUS_PENDING
from backend.applier.daily_limit import (
    DailyLimitExceeded,
    DailyLimitGuard,
    quota_day_start,
    resolve_daily_limit,
)
from backend.applier.harness.form_model import NO_ANSWER
from backend.applier.harness.outcome import NOT_SENT
from backend.applier.site_policy import site_of
from backend.browser import choices
from backend.config import settings
from backend.models import (
    Application,
    ApplicationEvent,
    AutopilotSetting,
    Job,
    JobMatch,
    PrepareRequest,
    SearchPlanItem,
    SearchSettings,
)
from backend.scraping import chrome_reader
from backend.utils.time import naive_utc_now

#: Application event: autopilot pressed the button that sends.
PRESSED = "autopilot_pressed"
logger = logging.getLogger(__name__)
START_SPREAD_MINUTES = 45
SITE_GAP_SPREAD = 0.5  # up to half of the gap more
RETRY_AFTER = timedelta(hours=1)  # Wait after a failed form before its one retry.
#: The same after a form that ended not sent for a reason: what it met is hardly gone in an hour.
#: A later version of the form code may do better at once.
NOT_SENT_RETRY_AFTER = timedelta(days=1)
RETRIES_A_DAY = 10  # Second forms of a job at most, so that they do not take a whole day.
MODEL_TRIES = 5  # Forms of one job at most, when no form model answered for them.

CONFIRMATION = {
    "prepare": [
        'JobPilot takes jobs by itself, "Apply first" before "Maybe", best first, opens their '
        "forms and fills them with your stored answers and your CV. It never presses the final send button.",
        "A page can receive what is typed into it before a form is sent. JobPilot fills forms "
        "only during the active hours.",
        f"It leaves each filled form open for you, at most {settings.WAITING_TABS_MAX} at a "
        "time, and waits until you have dealt with them.",
    ],
    "enabled": [
        "JobPilot fills and sends applications in your name, without showing them to you first.",
        "It sends at most your daily limit of applications, and starts forms only during the "
        "active hours.",
        "It sends a form only when every required field is filled and each answer is one that you "
        "stored or approved, stands in your profile, or that JobPilot chose by these rules.",
        "It answers what you stored no answer for. To what you would accept (nights, travel, a "
        "start soon) it gives the answer that keeps the application open. What your CV, your "
        "answers or the posting show, it says. A diploma, a licence, a registration, an earlier "
        "job or a relative there that they do not show is answered with no. A second look tries "
        "to refute each answer. You find them under Settings, Answers, and can change them there.",
        "It never makes up an answer on your right to work, nationality, health, criminal record, "
        "pay or a private matter. It chooses \"prefer not to say\" where the form offers it.",
        "No form that JobPilot picked waits for you. One that it cannot finish is closed without "
        "being sent, with the reason, and may be tried once more after a day or an update. One "
        "that may have been sent is never tried again. A form that you started keeps its tab.",
        "It attaches the newest CV that JobPilot made for the job, or your own CV, even when you "
        "have not looked at it.",
        "A sent application cannot be taken back. Pause stops JobPilot before the next one.",
    ],
    "accept_terms": [
        "JobPilot ticks the required privacy notice or terms of an application in your name, and "
        "sends forms that say that sending them accepts these.",
        "It keeps the words it accepted with the application. It does not read the linked pages.",
        "It never ticks marketing, talent pool or other optional boxes, and never signs or "
        "declares anything for you.",
    ],
    "auto_pick": [
        'JobPilot takes jobs by itself, "Apply first" before "Maybe", best first, up to your '
        "daily limit.",
        "When an employer's site needs an account, JobPilot may create one with your e-mail "
        "address and job-site password, at most 10 new accounts a day. It does this for a job it "
        "picked only when it may also accept required terms; otherwise that form is not sent.",
    ],
    "send_written": [
        "JobPilot sends texts that the form model wrote from your CV and profile: answers to "
        "open questions such as a motivation, and the cover letter where a form asks for it as a "
        "file. You see them only after they are sent.",
    ],
    "site_profile": [
        "JobPilot sends applications on LinkedIn, Indeed and Welcome to the Jungle. The profile "
        "you keep on that site goes to the employer with the application, as it is there. "
        "JobPilot does not read or check it.",
        "A form there that would send a document other than the one JobPilot attached is not sent.",
        "If you also let JobPilot accept required privacy notices, it accepts this notice of "
        "LinkedIn's own form for you, word for word, and sends the form: \"Your answers and "
        "resume will be saved to simplify future applications and personalize your experience. "
        "Learn more about how LinkedIn uses your data in AI-Assisted features that connect "
        "hirers and job seekers.\" With a notice in other words the form is not sent.",
    ],
    "declare_notices": [
        "JobPilot ticks a required box that only declares, in your name, that you have read and "
        "accepted a privacy notice or the terms of the application.",
        "It keeps the exact words it declared with the application. It does not read the linked "
        "pages, and it never declares a fact about you, such as that your answers are all true.",
    ],
    "verify_forms": [
        "At each step, JobPilot asks the form model whether the form is a genuine "
        "application for that job. It does not send the form when the "
        "form asks you to pay or buy, sells or shares your data beyond the application, looks "
        "like a scam, is not an application for this job, or cannot be judged.",
        "One finding at any step of the form is enough, whatever the model says of the steps "
        "after it. The model sees the part of the page that is on the screen at that step; what "
        "never came on the screen is read by JobPilot's fixed rules only. A page that is still "
        "loading is judged when it is there. A form the model gave no judgement of is held as "
        "well.",
        "In one case this check lets JobPilot send a form it would otherwise have held: a "
        "required box accepts a privacy notice or terms, and other words stand beside it that "
        "JobPilot's fixed rules do not know. When you also let JobPilot accept or declare such "
        "notices, and the model has found nothing wrong with the form so far, JobPilot ticks the "
        "box. It still leaves the box empty, and does not send the form, when its fixed rules find words about money, offers, "
        "a talent pool, a declaration of fact or an obligation there.",
    ],
}
OPTIONS = ("accept_terms", "auto_pick", "send_written", "site_profile", "declare_notices",
           "verify_forms")
#: The options each named level turns on. "custom" is any other mix while enabled.
LEVELS = {
    "careful": (),
    "full": OPTIONS,
}


@dataclass(frozen=True)
class Autopilot:
    source: Literal["off", "settings", "run"] = "off"
    paused: bool = False
    accept_terms: bool = False
    auto_pick: bool = False
    send_written: bool = False
    site_profile: bool = False
    declare_notices: bool = False
    verify_forms: bool = False
    active_from: str = "08:30"
    active_until: str = "20:30"
    stage: Literal["off", "find", "prepare", "send"] = "off"
    stopped_since: datetime | None = None
    #: Whether a level was ever saved. Before that, everything goes on as it did without one.
    chosen: bool = False

    @property
    def on(self) -> bool:
        return self.source != "off" and not self.paused

    @property
    def works(self) -> bool:
        return self.stage in ("prepare", "send") and not self.paused

    @property
    def picks(self) -> bool:
        return self.works and (self.auto_pick or self.stage == "prepare")

    @property
    def repeat_hours(self) -> float:
        """How long after its last search a board starts again by itself; 0 is never."""
        if self.stage == "off":
            return 0
        return max(0, settings.SEARCH_REPEAT_HOURS) or (24 if self.chosen else 0)

    @property
    def level(self) -> Literal["off", "careful", "full", "custom"]:
        """The named level this mix of options is, for the Settings page."""
        if self.source == "off":
            return "off"
        for name, options in LEVELS.items():
            if all(getattr(self, opt) == (opt in options) for opt in OPTIONS):
                return cast('Literal["off", "careful", "full", "custom"]', name)
        return "custom"


async def load(db: AsyncSession) -> Autopilot:
    row = await db.scalar(
        select(AutopilotSetting).where(AutopilotSetting.id == 1)
        .execution_options(populate_existing=True)
    )
    source = "settings" if row and row.enabled else "run" if settings.jobpilot_autopilot else "off"
    kept = row.stage if row else None
    if source == "off" or source == "run" and kept == "off" and row and row.paused:
        # Before the owner chose a level, the daily search followed its setting alone.
        stage = kept or ("find" if settings.SEARCH_REPEAT_HOURS > 0 else "off")
    else:
        stage = "send"
    stage = cast('Literal["off", "find", "prepare", "send"]', stage)
    if row is None:
        return Autopilot(source, stage=stage)
    return Autopilot(source, row.paused, row.accept_terms, row.auto_pick, row.send_written,
                     row.site_profile, row.declare_notices, row.verify_forms,
                     row.active_from, row.active_until,
                     stage=stage, stopped_since=row.stage_since if stage == "off" else None,
                     chosen=kept is not None)


async def asleep(db: AsyncSession) -> bool:
    """Whether the owner chose Off, and no search that he asked for since is under way.

    What a search finds is read and judged for a day after he asked for it.
    """
    since = (await load(db)).stopped_since
    return since is not None and not await db.scalar(
        select(SearchPlanItem.id).where(
            SearchPlanItem.requested_at > since,
            or_(SearchPlanItem.pending,
                SearchPlanItem.requested_at > naive_utc_now() - timedelta(days=1)),
        ).limit(1))


async def may_press_send(db: AsyncSession) -> bool:
    """Whether JobPilot may press the button that sends at all, after a review or without one."""
    return settings.jobpilot_auto_submit_enabled or (await load(db)).on


# ── When ──────────────────────────────────────────────────────────────────────


def _day(state: Autopilot, date) -> tuple[datetime, datetime]:
    """The active hours of a local day. Its start is drawn from the date: a restart keeps it."""
    late = random.Random(f"autopilot:{date.isoformat()}").uniform(0, START_SPREAD_MINUTES)
    start, end = (
        datetime.combine(date, time.fromisoformat(text)).astimezone()
        for text in (state.active_from, state.active_until)
    )
    return start + timedelta(minutes=late), end


def opens_at(state: Autopilot, now: datetime) -> datetime | None:
    """None during the active hours, else when they begin next. Naive UTC, as in the database."""
    moment = now.replace(tzinfo=timezone.utc)
    today = moment.astimezone().date()
    for date in (today, today + timedelta(days=1)):
        start, end = _day(state, date)
        if moment < start:
            return start.astimezone(timezone.utc).replace(tzinfo=None)
        if moment < end:
            return None
    raise AssertionError("tomorrow is always ahead")


def site_gap(request_id: int) -> float:
    """Seconds between forms on two sites, drawn from the number of the last one."""
    spread = random.Random(f"site:{request_id}").uniform(0, SITE_GAP_SPREAD)
    return settings.OTHER_HOST_GAP_SECONDS * (1 + spread)


# ── Just before the click ─────────────────────────────────────────────────────


async def before_click(
    request_id: int | None, *, accepted: list[str], written: bool, site_profile: bool = False,
    verified: bool = False, record: bool = True,
) -> str:
    """Why this form may not be sent now, or "".

    Read from the database at the last moment: the owner may have paused, switched an option off
    or answered for this application while the form was being filled.
    *verified*: the form model's judgement of this form was asked for and has passed.
    *record*: write the accepted terms down, because the click follows at once.
    """
    async with database.AsyncSessionLocal() as db:
        row = await db.get(PrepareRequest, request_id or 0)
        if row is None or row.status != "filling" or row.application_id is None:
            return "this form is not in the queue any more"
        try:
            await (await DailyLimitGuard.from_settings(db)).renew_for_today(row.application_id)
        except DailyLimitExceeded:
            return "today's limit of applications is reached"
        from backend.applier import prepare  # noqa: PLC0415 - import cycle

        if await prepare._used_today(db, but=row.application_id) >= await resolve_daily_limit(db):
            return "today's limit of applications is reached"
        state = await load(db)
        if not state.on:
            return "autopilot was paused or switched off"
        # A form that started in the active hours can be ready after them.
        if opens_at(state, naive_utc_now()) is not None:
            return "the active hours are over"
        if row.auto_picked and row.job_match_id not in await _wanted(db):
            return "this job is rejected or closed now, or a filter excludes it"
        if accepted and not (state.accept_terms or state.declare_notices):
            return "you no longer let JobPilot accept terms"
        if written and not state.send_written:
            return "you no longer let JobPilot send texts it wrote"
        if site_profile and not state.site_profile:
            return "you do not let JobPilot send your profile on this site"
        if state.verify_forms and not verified:
            return "you switched the form check on after this form was started"
        application = await db.get(Application, row.application_id, populate_existing=True)
        if application is None or application.status != STATUS_PENDING:
            return "this application has changed"
        if record:
            application.accepted_terms = list(accepted) or None
            await db.commit()
    return ""


async def note_pressed(request_id: int | None) -> None:
    """Write the click into the history, after it. Whether the site took it is another matter."""
    try:
        async with database.AsyncSessionLocal() as db:
            row = await db.get(PrepareRequest, request_id or 0)
            if row is not None and row.application_id is not None:
                db.add(ApplicationEvent(
                    application_id=row.application_id, event_type=PRESSED,
                    details="Autopilot pressed the button that sends, without a review.",
                ))
                await db.commit()
    except Exception as exc:  # noqa: BLE001 - the click has happened: its outcome counts
        logger.warning("Could not note the click of autopilot: %s", type(exc).__name__)


async def note_accepted(request_id: int | None, accepted: list[str]) -> None:
    """Keep what was ticked, also when the owner sends the form himself, and nothing else."""
    async with database.AsyncSessionLocal() as db:
        row = await db.get(PrepareRequest, request_id or 0)
        application = await db.get(Application, row.application_id or 0) if row else None
        if application is not None:
            application.accepted_terms = list(accepted) or None
            await db.commit()


# ── Which jobs ────────────────────────────────────────────────────────────────


async def _wanted(db: AsyncSession, *verdicts: str) -> dict[int, int]:
    """The matches that JobPilot may apply to now, each with its job: "Apply first", then "Maybe",
    the best first. *verdicts*: only these.

    The owner's decision of 2027-01-01: only a job that the model rejected is left out.
    """
    from backend.monitor.shortlist import criteria_hash

    search = (await db.scalars(select(SearchSettings).limit(1))).first()
    digest = criteria_hash(search.criteria or {} if search else {})
    # One job can have several matches: an answer to any of them holds for the job.
    unwanted = select(JobMatch.job_id).where(or_(
        JobMatch.owner_label == "reject", JobMatch.triage == "closed",
        JobMatch.status.in_(("skipped", "rejected", "applying", "applied")),
    ))
    rows = await db.execute(
        select(JobMatch.id, Job)
        .join(Job, Job.id == JobMatch.job_id)
        .where(
            JobMatch.triage.in_(verdicts or ("apply", "maybe")), JobMatch.criteria_hash == digest,
            JobMatch.job_id.not_in(unwanted),
            func.coalesce(Job.apply_url, Job.url, "") != "",
        )
        .order_by(JobMatch.triage, JobMatch.score.desc(), JobMatch.id)
    )
    rows = list(rows)
    if not rows:
        return {}
    from backend.matching.scorer import passes_filters  # noqa: PLC0415 - import cycle
    from backend.monitor import poller  # noqa: PLC0415 - import cycle
    from backend.monitor.store import raw_to_details  # noqa: PLC0415 - import cycle

    filters = await poller._load_filters(db)
    jobs = {job.id: job for _, job in rows}
    passed = {job_id for job_id, job in jobs.items()
              if passes_filters(raw_to_details(job), filters)}
    return {match_id: job.id for match_id, job in rows if job.id in passed}


@cache
def _forms_changed() -> datetime:
    """When the code that fills forms last changed on this computer (naive UTC)."""
    newest = max(path.stat().st_mtime for path in Path(__file__).parent.rglob("*.py"))
    return datetime.fromtimestamp(newest, timezone.utc).replace(tzinfo=None)


def _may_try_again(last: PrepareRequest, now: datetime) -> bool:
    """Whether enough has changed since this failed form for its one retry."""
    if last.status != "failed" or last.finished_at is None or last.target_id is not None:
        return False
    if (last.reason or "").startswith(NOT_SENT) and NO_ANSWER not in (last.reason or ""):
        return last.finished_at <= max(now - NOT_SENT_RETRY_AFTER, _forms_changed())
    return last.finished_at <= now - RETRY_AFTER


async def _retryable(db: AsyncSession) -> set[int]:
    """Jobs whose last form failed, tried once, with nothing that may have been sent.

    A try for which no form model answered does not count, up to ``MODEL_TRIES`` in all.
    """

    requests: dict[int, list[PrepareRequest]] = {}
    for job_id, request in await db.execute(
        select(JobMatch.job_id, PrepareRequest)
        .join(PrepareRequest, PrepareRequest.job_match_id == JobMatch.id)
        .order_by(PrepareRequest.id)
    ):
        requests.setdefault(job_id, []).append(request)
    now, ready = naive_utc_now(), set()
    for job_id, tries in requests.items():
        last = tries[-1]
        counted = sum(NO_ANSWER not in (request.reason or "") for request in tries)
        if _may_try_again(last, now) and counted <= 1 and len(tries) < MODEL_TRIES:
            ready.add(job_id)
    if not ready:
        return set()
    applications = await db.execute(
        select(Application, JobMatch.job_id)
        .join(Application, Application.job_match_id == JobMatch.id)
        .where(JobMatch.job_id.in_(ready))
    )
    pairs = list(applications)
    safe = {STATUS_CANCELLED, STATUS_FAILED}
    blocked = {
        job_id for application, job_id in pairs
        if application.status in BLOCKS_NEW_ATTEMPT or application.status not in safe
    }
    if pairs:
        newest = {}
        pressed = set()
        for event in await db.scalars(
            select(ApplicationEvent)
            .where(ApplicationEvent.application_id.in_([app.id for app, _ in pairs]))
            .order_by(ApplicationEvent.event_date.desc(), ApplicationEvent.id.desc())
        ):
            newest.setdefault(event.application_id, event.event_type)
            if event.event_type == PRESSED:
                pressed.add(event.application_id)
        blocked |= {
            job_id for application, job_id in pairs
            if newest.get(application.id) not in ("attempt_failed", "failed")
        }
        blocked |= {job_id for application, job_id in pairs if application.id in pressed}
    return ready - blocked


async def _untried(db: AsyncSession, *verdicts: str) -> dict[int, int]:
    """Each job of :func:`_wanted` which nobody has queued or applied to, with its best match."""
    tried = set(await db.scalars(select(JobMatch.job_id).where(or_(
        JobMatch.id.in_(select(PrepareRequest.job_match_id)),
        JobMatch.id.in_(select(Application.job_match_id)
                        .where(Application.job_match_id.is_not(None))),
    ))))
    tried -= await _retryable(db)
    wanted = await _wanted(db, *verdicts)
    from backend.monitor.store import repost_key  # noqa: PLC0415 - import cycle

    # Two cards of one posting under two company names become the same only once both are read.
    postings = {job.id: repost_key(job) for job in await db.scalars(
        select(Job).where(Job.id.in_({*tried, *wanted.values()})))}
    taken = {postings.get(job_id) for job_id in tried} - {None}
    best: dict[int, int] = {}
    for match_id, job_id in wanted.items():
        posting = postings.get(job_id)
        if job_id in tried or job_id in best or posting in taken:
            continue
        best[job_id] = match_id
        if posting:
            taken.add(posting)
    return best


async def left_to_pick(db: AsyncSession) -> tuple[int, int]:
    """How many jobs are left in "Apply first" and in "Maybe", for the screen."""
    return len(await _untried(db, "apply")), len(await _untried(db, "maybe"))


async def _retries_today(db: AsyncSession) -> int:
    """How many forms of today, also queued ones, are the second of their job."""
    earlier, its_match = aliased(PrepareRequest), aliased(JobMatch)
    return await db.scalar(select(func.count(PrepareRequest.id)).join(
        JobMatch, JobMatch.id == PrepareRequest.job_match_id).where(
        PrepareRequest.auto_picked,
        or_(PrepareRequest.status == "queued", PrepareRequest.started_at >= quota_day_start()),
        # A job can have a second match, with another CV: it is the same job.
        select(earlier.id).join(its_match, its_match.id == earlier.job_match_id).where(
            its_match.job_id == JobMatch.job_id,
            earlier.id < PrepareRequest.id).exists())) or 0


async def candidates(db: AsyncSession) -> list[int]:
    """The best match of each wanted job that nobody has queued or applied to."""
    best = await _untried(db)
    if paused := choices.paused_sites() | set(await chrome_reader.objections()):
        # They take no room in the queue, so all of them would be queued while the owner is away.
        links = {match_id: link for match_id, link in await db.execute(
            select(JobMatch.id, func.coalesce(Job.apply_url, Job.url))
            .join(Job, Job.id == JobMatch.job_id).where(JobMatch.id.in_(best.values())))}
        best = {job_id: match_id for job_id, match_id in best.items()
                if site_of(links[match_id]) not in paused}
    # A job that had its first form waits for those that had none, and takes its share of a day.
    tried = await _retryable(db)
    again = [match_id for job_id, match_id in best.items() if job_id in tried]
    room = max(0, RETRIES_A_DAY - await _retries_today(db)) if again else 0
    return [match_id for job_id, match_id in best.items() if job_id not in tried] + again[:room]


async def withdraw(db: AsyncSession) -> None:
    """Take back the picked jobs that are not wanted any more. They may be picked again."""
    rows = list(await db.scalars(select(PrepareRequest).where(
        PrepareRequest.status == "queued", PrepareRequest.auto_picked)))
    wanted = await _wanted(db) if rows else {}
    for row in rows:
        if row.job_match_id not in wanted:
            await db.delete(row)
    await db.commit()


async def pick(db: AsyncSession, room: int) -> int:
    """Queue up to *room* of them; a job that cannot be queued is passed over."""
    from backend.applier import prepare  # noqa: PLC0415 - import cycle

    queued = 0
    for match_id in await candidates(db) if room > 0 else []:
        if queued >= room:
            break
        try:
            await prepare.enqueue(db, [match_id], {}, auto_picked=True)
            queued += 1
        except (prepare.Refused, ValueError, LookupError):
            continue  # no usable link, a site JobPilot does not use, or a form already sent
    return queued


__all__ = [
    "Autopilot", "CONFIRMATION", "OPTIONS", "before_click", "candidates", "left_to_pick", "load",
    "may_press_send", "note_accepted", "note_pressed", "opens_at", "pick", "site_gap", "withdraw",
]
