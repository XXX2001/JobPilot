"""The prepare queue: which form may be filled next, and what becomes of each filled tab.

Every form JobPilot fills has a ``prepare_requests`` row, also one started with "Apply".
The pace, the waiting tabs and the blocked sites are read from these rows, so a restart
forgets none of them. At Send the queue settles every form, whoever selected the job.
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import re
import time
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from itertools import pairwise
from pathlib import Path
from types import SimpleNamespace
from typing import Literal
from urllib.parse import parse_qsl, urlencode, urlsplit

from pydantic import BaseModel
from sqlalchemy import and_, delete, false, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend import database
from backend.applier import (
    BLOCKS_NEW_ATTEMPT,
    POSSIBLY_SUBMITTED_STATUSES,
    RESULT_AWAITING_USER,
    RESULT_CANCELLED,
    RESULT_CONFIRMED,
    RESULT_FAILED,
    RESULT_NEEDS_VERIFICATION,
    STATUS_AWAITING_SUBMISSION,
    STATUS_NEEDS_VERIFICATION,
    STATUS_PENDING,
    UNRESOLVED_STATUSES,
    autopilot,
)
from backend.applier.daily_limit import quota_day_start, resolve_daily_limit
from backend.applier.harness.form_model import NO_ANSWER
from backend.applier.harness.outcome import MAYBE_SENT, NOT_SENT
from backend.applier.manual_apply import SENT_PERHAPS
from backend.applier.recorder import mark_submitted
from backend.applier.site_policy import may_automate, owner_message, site_of
from backend.applier.verification import PROBE_JS, classify_page, receipt_baseline
from backend.browser import choices, chrome, sessions
from backend.config import settings
from backend.llm import usage
from backend.llm.base import LLMJSONError
from backend.llm.structured import NO_ANSWER as NO_REPLY
from backend.llm.structured import ask
from backend.matching.gazetteer import fold
from backend.models import (
    Application,
    ApplicationEvent,
    Job,
    JobMatch,
    OpenQuestion,
    PrepareRequest,
)
from backend.monitor.awake import keep_awake
from backend.scraping import chrome_reader
from backend.security.sanitizer import sanitize_url
from backend.utils.time import naive_utc_now

logger = logging.getLogger(__name__)


class _BusyTick(logging.Filter):
    """Drop the scheduler's warning that a tick was skipped while a form is being filled.

    One tick fills one whole form, so every tick in between is skipped: that is the design,
    and a warning every few seconds hid the real ones. Other jobs keep their warning.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        if record.name != "apscheduler.scheduler":
            return True
        message = record.getMessage()
        return not ("prepare_tick" in message
                    and "maximum number of running instances" in message)


logging.getLogger("apscheduler.scheduler").addFilter(_BusyTick())

ACTIVE = ("queued", "filling", "ready", "needs_owner")
WAITING = ("ready", "needs_owner")
#: Application events: a site answered with a CAPTCHA or a refusal; the daily alert went out.
SITE_BLOCKED, DAILY_ALERT = "site_blocked", "daily_alert"
BLOCK_PAUSE = timedelta(minutes=15)
BLOCK_PAUSE_MAX = timedelta(hours=24)
NO_LINK = "This job has no application link. Paste the employer's application link."
SAME_LINK = (
    "Another picked job has the same application link. Leave this one out, or paste its own link."
)
TAB_UNKNOWN = (
    "JobPilot does not know the tab of this form. Close it yourself, then confirm Not sent."
)
TAB_CONFIRMS = (
    "The tab seems to show a confirmation. Look at it, then press Sent, or confirm Not sent."
)
CHROME_SILENT = (
    "The JobPilot Chrome does not answer. Close any open dialog box there, then try again."
)
#: Until 2027-01-01 a form that waited too long ended so, and its job waited for the owner.
PARKED = (
    "This form waited too long and JobPilot closed its tab to save memory. JobPilot did not send "
    "it. Say Not sent to start it again."
)
#: A form that the owner has not dealt with, also one that was interrupted.
_UNANSWERED = or_(
    PrepareRequest.status.in_(WAITING),
    and_(PrepareRequest.status == "failed", Application.status.in_(UNRESOLVED_STATUSES)),
)
_HAS_A_TAB = or_(PrepareRequest.status.in_(WAITING), PrepareRequest.target_id.is_not(None))
# After a form that no model answered for, autopilot's picks wait: each would fail the same way.
MODEL_PAUSE = timedelta(minutes=30)
MODELS_SILENT = "No form model answers. JobPilot tries again by itself."
TAB_OPEN = "JobPilot could not close the filled tab. Close it in the JobPilot Chrome, then try again."

# Why the last tick could not begin although a request was due; the requests keep their place.
_stopped: "Pause | None" = None
_models_asked_after = 0.0
_alert_after = 0.0
_chrome_try_after = 0.0


class Refused(Exception):
    """The owner's request cannot be done now; the message is for the owner."""

    def __init__(
        self, message: str, match_ids: list[int] | None = None, *, can_confirm: bool = False,
        needs_link: bool = False,
    ):
        super().__init__(message)
        self.match_ids = match_ids or []
        self.needs_link = needs_link  # another application link would solve it
        self.can_confirm = can_confirm  # the owner may insist after a look at the tab


@dataclass(frozen=True)
class Pause:
    """Why no form starts now, for the owner."""

    reason: str
    message: str
    until: datetime | None = None


# ── Which posting, which site ─────────────────────────────────────────────────


def host_of(url: str) -> str:
    return (urlsplit(url).hostname or "").lower().removeprefix("www.")


def posting_key(url: str) -> str:
    """The same form behind two links: tracking parts and a final /apply do not count."""
    try:
        parts = urlsplit(url)
    except ValueError:  # A broken link in the database is only equal to itself.
        return url
    if (parts.hostname or "").lower() in {"www.linkedin.com", "linkedin.com"}:
        from backend.applier.receipts import linkedin_id

        if posting := linkedin_id(url):
            return f"linkedin:{posting}"
    # One Greenhouse posting has several addresses, also on the employer's own site.
    number = dict(parse_qsl(parts.query)).get("gh_jid")
    if not number and host_of(url).endswith("greenhouse.io"):
        found = re.search(r"/jobs/(\d+)", parts.path)
        number = found and found[1]
    if number:
        return f"greenhouse:{number}"
    query = [
        (key, value)
        for key, value in parse_qsl(parts.query, keep_blank_values=True)
        if not re.match(r"utm_|gh_src$|lever-|source$|src$|ref$|trk$|fbclid$|gclid$", key.lower())
    ]
    path = re.sub(r"/(?:apply|application)$", "", parts.path.rstrip("/"))
    return f"{host_of(url)}{path}?{urlencode(sorted(query))}#{parts.fragment}"


async def blocking_application(
    db: AsyncSession, match_id: int, apply_url: str = "", *, exclude: int | None = None,
) -> Application | None:
    """An application to this job, or to the same link, that was or could still be sent."""
    job_id = await db.scalar(select(JobMatch.job_id).where(JobMatch.id == match_id))
    key = posting_key(apply_url) if apply_url else ""
    rows = await db.execute(
        select(Application, JobMatch.job_id, Job.apply_url, Job.url, PrepareRequest.apply_url)
        .join(JobMatch, JobMatch.id == Application.job_match_id)
        .join(Job, Job.id == JobMatch.job_id)
        .outerjoin(PrepareRequest, PrepareRequest.application_id == Application.id)
        .where(Application.status.in_(BLOCKS_NEW_ATTEMPT), Application.id != (exclude or 0))
        .order_by(Application.id.desc())
    )
    for application, other_job, job_link, posting, used in rows:
        link = used or job_link or posting
        if other_job == job_id or key and link and posting_key(link) == key:
            return application
    return None


def blocked_message(application: Application) -> str:
    if application.status in UNRESOLVED_STATUSES:
        if (application.notes or "").startswith(MAYBE_SENT):
            return MAYBE_SENT
        return (
            "An earlier application to this job is still open. Look on the job site, then say in "
            "JobPilot whether it was sent before applying again."
        )
    return "An application to this job, or through the same link, was already sent."


# ── Pace ──────────────────────────────────────────────────────────────────────


async def next_start(
    db: AsyncSession, host: str, *, exclude: int | None = None,
) -> tuple[datetime, bool]:
    """When a form on *host* may start (naive UTC), and whether the site blocked JobPilot."""
    ended = func.coalesce(PrepareRequest.finished_at, PrepareRequest.started_at)
    begun = (
        select(PrepareRequest, ended.label("ended"), Application.status.label("application"))
        .outerjoin(Application, Application.id == PrepareRequest.application_id)
        .where(PrepareRequest.started_at.is_not(None), PrepareRequest.id != (exclude or 0))
        .order_by(ended.desc(), PrepareRequest.id.desc())
    )
    start, blocked = datetime.min, False
    last = (await db.execute(begun.limit(1))).first()
    if last:
        gap = settings.OTHER_HOST_GAP_SECONDS
        if (await autopilot.load(db)).works:
            gap = autopilot.site_gap(last.PrepareRequest.id)
        start = last.ended + timedelta(seconds=gap)
    # A form can have begun elsewhere and met its CAPTCHA on this site.
    here = and_(ApplicationEvent.event_type == SITE_BLOCKED,
                ApplicationEvent.details == blocked_text(host))
    met_here = select(ApplicationEvent.application_id).where(here)
    # Until 2027-01-01 an event named no host: it is of the host that its form began on.
    here = or_(here, and_(
        ApplicationEvent.event_type == SITE_BLOCKED, PrepareRequest.host == host,
        ApplicationEvent.details == "The site asked for a CAPTCHA or refused the page."))
    rows = (await db.execute(begun.where(or_(
        PrepareRequest.host == host, PrepareRequest.application_id.in_(met_here))).limit(20))).all()
    if not rows:
        return start, blocked
    # Drawn from the row's number: every look, also after a restart, gives the same gap.
    gap = random.Random(rows[0].PrepareRequest.id).uniform(*settings.SAME_HOST_GAP_SECONDS)
    start = max(start, rows[0].ended + timedelta(seconds=gap))
    refusals = {
        application_id: at
        for application_id, at in await db.execute(
            select(ApplicationEvent.application_id, func.max(ApplicationEvent.event_date))
            .join(PrepareRequest,
                  PrepareRequest.application_id == ApplicationEvent.application_id)
            .where(
                here,
                ApplicationEvent.application_id.in_(
                    [row.PrepareRequest.application_id for row in rows]
                ),
            )
            .group_by(ApplicationEvent.application_id)
        )
    }
    count, latest = 0, None
    for row in rows:
        at = refusals.get(row.PrepareRequest.application_id)
        if at is not None:
            count, latest = count + 1, latest or max(at, row.ended)
        elif row.PrepareRequest.status != "failed" and row.application != "cancelled":
            break  # A form that went through ends the series; a failed or stopped one does not.
    if latest is not None:
        until = latest + min(BLOCK_PAUSE * 2 ** (count - 1), BLOCK_PAUSE_MAX)
        blocked = until > start
        start = max(start, until)
    return start, blocked


def blocked_text(host: str) -> str:
    """The details of a SITE_BLOCKED event; :func:`next_start` finds the host's events by it."""
    return f"{host} asked for a CAPTCHA or refused the page."


async def note_blocked(request_id: int, url: str) -> None:
    """The page at *url* asked for a CAPTCHA or was refused: pause its host, and the host that
    the form began on. A job board that only led to the page did nothing, and is not paused."""
    async with database.AsyncSessionLocal() as db:
        row = await db.get(PrepareRequest, request_id)
        if row is not None and row.application_id is not None:
            board = site_of(row.apply_url)
            led_away = board in choices.SITES and site_of(url) != board
            for host in {host_of(url)} if led_away else {host_of(url), row.host}:
                db.add(ApplicationEvent(
                    application_id=row.application_id, event_type=SITE_BLOCKED,
                    details=blocked_text(host)))
            await db.commit()


def _for_owner(auto: autopilot.Autopilot):
    """The queue leaves tabs for review only below Send."""
    return false() if auto.on else _UNANSWERED


async def waiting_tabs(db: AsyncSession) -> int:
    """Filled tabs that wait for the owner, also those of a form cut off by a restart."""
    return await db.scalar(
        select(func.count(PrepareRequest.id))
        .outerjoin(Application, Application.id == PrepareRequest.application_id)
        .where(_for_owner(await autopilot.load(db)), _HAS_A_TAB)
    ) or 0


async def tabs_max(db: AsyncSession) -> int:
    if (await autopilot.load(db)).on:
        return max(settings.WAITING_TABS_MAX, settings.AUTOPILOT_TABS_MAX)
    return settings.WAITING_TABS_MAX


# A button that can send a form or a profile, and the ones that only open a form.
_SENDING = re.compile(
    r"\b(?:submit\w*|send\w*|envo\w*|soume\w*|transme\w*|depose\w*|valid\w*|confirm\w*|finish|complete|"
    r"finali[sz]\w*|termine\w*|absenden|abschicken|einreichen|ubermitteln|abschlie\w*|fertigstellen|"
    r"einsenden|versenden|enviar|verzenden|deliver|process (?:my |the |your )?application|"
    r"(?:create|share|send) (?:my |your )?profile|"
    r"place (?:your |my )?application|interested|interess\w*|create (?:an |my )?account|register|sign up|creer (?:un|mon) compte|"
    r"s'inscrire|registrieren|konto (?:erstellen|anlegen))\b")
_APPLYING = re.compile(r"\b(?:apply|postule\w*|candidat\w*|bewerb\w*)\b")
_BY_HAND = re.compile(r"\b(?:manual(?:ly)?|manuellement|manuell)\b")
_FILLS = frozenset({"fill", "select", "write", "upload"})
# What a page says once an application arrived, in words too loose to call it sent.
_A_RECEIPT = re.compile(
    r"\b(?:applications?|applied|applying|candidature|postule|bewerbung|unterlagen|dossier)\b.{0,80}"
    r"\b(?:received|submitted|sent|arrived|already|recue?s?|arrivee?s?|envoyee?s?|transmise?s?|enregistree?s?|"
    r"prise en compte|on its way|eingegangen|erhalten|ubermittelt|gesendet|abgeschickt)\b|"
    r"\b(?:received|submitted|sent|already|thanks?|recu|deja|merci (?:pour|d'avoir)|erhalten|bereits|dank\w*)\b"
    r".{0,80}\b(?:application|applied|applying|candidature|postule|bewerbung|unterlagen|dossier|beworben)\b")


def _completed_steps(attempt_id: str | None) -> list[dict]:
    """Only a complete local trace can stand in for missing queue metadata."""
    if not re.fullmatch(r"[0-9a-f]{12}", attempt_id or ""):
        return []
    path = Path(settings.jobpilot_data_dir) / "attempts" / str(attempt_id) / "steps.jsonl"
    try:
        steps = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        if (steps and all(isinstance(step, dict) and isinstance(step.get("kind"), str) for step in steps)
                and steps[-1]["kind"] == "end"):
            return steps
    except (OSError, ValueError):
        pass
    return []


def _was_ready(attempt_id: str | None) -> bool:
    steps = _completed_steps(attempt_id)
    return next((step.get("result") == "ready" for step in reversed(steps)
                 if step["kind"] == "check" and step.get("target") == "Ready check"), False)


def _never_sent_by_jobpilot(attempt_id: str | None) -> bool:
    """Only a known entry click before filling can safely name the application."""
    steps = _completed_steps(attempt_id)
    if not steps or "possible send" in str(steps[-1].get("result", "")):
        return False
    try:
        filled = False
        for step, after in pairwise(steps):
            filled = filled or step["kind"] in _FILLS
            words = fold(step["target"]).replace("\u2019", "'") if step["kind"] == "click" else ""
            if _SENDING.search(words) or _APPLYING.search(words) and (
                    filled or not _BY_HAND.search(words) and after["kind"] != "entry"):
                return False
    except (OSError, ValueError, KeyError, TypeError):
        return False
    return True


#: How long nothing may move in a tab before it counts as left.
IDLE = timedelta(minutes=10)
#: A tab that somebody used after JobPilot stays open this long after the last change in it.
THEIRS = timedelta(days=1)
# The first look leaves a mark in the page, which a restart of JobPilot does not lose. It reads
# the frames as well. `same`: these are still the documents that the form driver read; `known`: no
# one can have pressed anything before the first look, because that was when JobPilot handed the tab
# over, or because nothing was pressed at all.
_TAB_JS = r"""handed => {
    const pages = [], texts = [], fields = [], seen = e => e.getClientRects().length > 0;
    let hidden = false;
    const walk = (w, root) => {  // the page, its open shadow roots and the frames in both
        texts.push((root.body || root).innerText ?? [...root.children].map(e => e.innerText || '').join('\n'));
        for (const e of root.querySelectorAll('*')) {
            if (e.shadowRoot) walk(w, e.shadowRoot);
            if (e.matches('input, textarea, select') && e.type !== 'hidden' && seen(e)) fields.push(e);
            if (!e.matches('iframe, frame') || !seen(e)) continue;
            let inside = null;
            try { inside = e.contentDocument && e.contentWindow; } catch {}
            if (inside) { pages.push(inside); walk(inside, inside.document); }
            else if (!/captcha|^challenges\.cloudflare/i.test(URL.parse?.(e.src)?.host || '')) hidden = true;
        }
    };
    pages.push(window);
    walk(window, document);
    const drivers = pages.map(w => w.__jobpilotHarness).filter(Boolean);
    const sum = key => drivers.reduce((n, d) => n + (d[key] || 0), 0);
    const mark = JSON.stringify([pages.length, sum('presses') + sum('submitted'), ...fields.map(e =>
        e.type === 'password' ? e.value.length : [e.checked, e.value])]);
    const same = drivers.length === pages.length;  // a frame that loaded anew has no driver
    const left = window.__jobpilotLeft ??= {
        mark, since: Date.now(), used: false, known: same && (handed || !sum('presses'))};
    if (left.mark !== mark) Object.assign(left, {mark, since: Date.now(), used: true});
    return JSON.stringify({same, submitted: sum('submitted'), hidden, known: left.known, used: left.used,
        still: (Date.now() - left.since) / 1000, text: texts.join('\n').slice(0, 60000)});
}"""
_LEFT_JS, _HANDED_JS = f"() => ({_TAB_JS})(false)", f"() => ({_TAB_JS})(true)"
type LeftTab = Literal["gone", "unreadable", "in use", "used", "sent", "untouched"]


async def _left_tab(target: str) -> LeftTab:
    """What became of the tab of a form that JobPilot left open.

    "sent": a form was submitted, or words of a receipt stand there, also beside a job search or
    similar jobs. "used": somebody typed or pressed there, or opened another page, or may have done
    so before the first look, and then left it for a day.
    """
    try:
        tab = await find_tab(target)
        if tab is None:
            return "gone"
        async with asyncio.timeout(10):
            state = json.loads(await tab.evaluate(_LEFT_JS))
        still = timedelta(seconds=state["still"])
    except Exception:  # noqa: BLE001 - an open dialog, or a page that is loading
        return "unreadable"
    if still < IDLE:
        return "in use"
    if state["submitted"] or _A_RECEIPT.search(fold(state["text"])) or (
            classify_page(text=state["text"], invalid_count=0, url="").outcome == "confirmed"):
        return "sent"
    if state["used"] or state["hidden"] or not state["same"] or not state["known"]:
        return "used" if still >= THEIRS else "in use"
    return "untouched"


async def _end_picked(db: AsyncSession) -> None:
    """Retire old hand-offs at Send, including hand picks and interrupted runs.

    No tab is pressed. A closed tab cannot exclude a human send. Release a slot only
    for an untouched, observed form with a complete trace and no doubt or click.
    """
    if not (await autopilot.load(db)).on:
        return
    now = naive_utc_now()
    rows = list(await db.scalars(
        select(PrepareRequest).outerjoin(Application, Application.id == PrepareRequest.application_id)
        .where(or_(
            PrepareRequest.status.in_(WAITING),
            and_(PrepareRequest.status.in_(("failed", "closed")), or_(
                Application.status.in_((STATUS_AWAITING_SUBMISSION, STATUS_PENDING)),
                and_(Application.status == STATUS_NEEDS_VERIFICATION, or_(
                    PrepareRequest.target_id.is_not(None),
                    func.coalesce(PrepareRequest.reason, "").not_like(f"{MAYBE_SENT}%"))),
            )),
        ))
    ))
    for row in rows:
        target = row.target_id
        if await _confirmed(db, row) == "confirmed":
            if target:
                await close_tab(target)
            continue
        tab = await _left_tab(target) if target else "gone"
        # Leave an active tab alone. The outcome still becomes final when the
        # evidence is insufficient, even if Chrome cannot close the tab.
        reason = row.reason or ""
        safe = (tab == "untouched" and row.status in WAITING
                and SENT_PERHAPS not in reason and not reason.startswith(MAYBE_SENT)
                and await asyncio.to_thread(_never_sent_by_jobpilot, row.attempt_id))
        if safe and target:
            # The trace read can take time. A disappeared tab during that read
            # is not one that we ourselves closed.
            tab = await _left_tab(target)
            safe = tab == "untouched"
        closed = tab == "gone" or (tab not in ("in use", "unreadable") and await close_tab(target))
        # Read again under the write lock. In particular a receipt or a tracker
        # update during the Chrome read must never be replaced with a failure.
        await _settle(db)
        await db.refresh(row)
        app = await db.get(Application, row.application_id or 0, populate_existing=True)
        if app and app.status not in UNRESOLVED_STATUSES:
            await db.commit()
            continue
        pressed = await db.scalar(select(ApplicationEvent.id).where(
            ApplicationEvent.application_id == row.application_id,
            ApplicationEvent.event_type == autopilot.PRESSED))
        safe = bool(safe and closed and app and app.status == STATUS_AWAITING_SUBMISSION
                    and not pressed and row.status in WAITING and row.target_id == target)
        row.form_complete = bool(row.form_complete or row.status == "ready"
                                 or await asyncio.to_thread(_was_ready, row.attempt_id))
        row.status = "failed"
        row.finished_at = row.finished_at or now
        if closed:
            row.target_id = None
        if safe:
            # Some old hand-offs only named the missing fact in OpenQuestion.
            # Preserve the question for answer matching before retiring it.
            cause = reason.partition("Filled:")[0].strip().removeprefix(
                "Finish the form in the open tab: ").replace("questions for you:", "no answer for:")
            if "open tab" in cause.lower() or not cause:
                cause = "complete form left before sending" if row.form_complete else "form left unfinished"
            questions = await db.scalars(select(OpenQuestion.question).where(
                OpenQuestion.status == "open", OpenQuestion.job_match_id == row.job_match_id))
            if missing := [q for q in questions if q not in cause]:
                cause = "no answer for: " + ", ".join(missing) + ". " + cause
            row.reason = f"{NOT_SENT}{cause}"[:900]
        elif not reason.startswith(MAYBE_SENT):
            cause = ("the send button was pressed" if pressed else
                     "the run was interrupted" if reason == "interrupted" else
                     "possible earlier submission" if SENT_PERHAPS in reason else
                     f"no proof of non-submission (tab {tab})")
            row.reason = f"{MAYBE_SENT} {cause}."
        if app and (app.status != STATUS_NEEDS_VERIFICATION or app.notes != row.reason):
            app.status = "cancelled" if safe else STATUS_NEEDS_VERIFICATION
            app.notes = row.reason
            if safe:
                app.applied_at = app.quota_reserved_at = None
                await db.execute(update(JobMatch).where(
                    JobMatch.id == row.job_match_id, JobMatch.status == "applying",
                ).values(status="new"))
            db.add(ApplicationEvent(
                application_id=app.id, event_type="attempt_failed" if safe else app.status,
                details=row.reason))
        await db.execute(update(OpenQuestion).where(
            OpenQuestion.status == "open", OpenQuestion.job_match_id == row.job_match_id
        ).values(status="dropped"))
        await db.commit()

    # Import the last check once for old failures, including those with no surviving tab.
    legacy = list(await db.scalars(select(PrepareRequest).where(
        PrepareRequest.status == "failed", PrepareRequest.form_complete.is_(None),
        PrepareRequest.reason.like(f"{NOT_SENT}%"))))
    for previous in legacy:
        previous.form_complete = await asyncio.to_thread(_was_ready, previous.attempt_id)

    # Pre-queue versions could leave an application without a recoverable tab.
    orphaned = await db.scalars(select(Application).where(
        Application.status == STATUS_AWAITING_SUBMISSION, Application.method != "manual",
        ~select(PrepareRequest.id).where(PrepareRequest.application_id == Application.id).exists()))
    for app in orphaned:
        app.status = STATUS_NEEDS_VERIFICATION
        app.notes = f"{MAYBE_SENT} No record of the form survived."
        if app.job_match_id:
            await db.execute(update(OpenQuestion).where(
                OpenQuestion.status == "open", OpenQuestion.job_match_id == app.job_match_id
            ).values(status="dropped"))
        db.add(ApplicationEvent(application_id=app.id, event_type=app.status, details=app.notes))
    await db.commit()


def _tabs_message(limit: int) -> str:
    return (
        f"{limit} filled forms are waiting for you. "
        "Send one, or say that you do not send it, and the next one starts."
    )


async def _used_today(db: AsyncSession, but: int | None = None) -> int:
    """Applications of today: sent, possibly sent, or still pending from a click today."""
    day = quota_day_start()
    conditions = [
        Application.method != "manual",
        or_(
            and_(
                Application.status.in_(POSSIBLY_SUBMITTED_STATUSES),
                or_(Application.created_at >= day, Application.applied_at >= day,
                    Application.quota_reserved_at >= day),
            ),
            and_(Application.status == STATUS_PENDING, Application.quota_reserved_at >= day),
        ),
    ]
    if but is not None:
        conditions.append(Application.id != but)
    return await db.scalar(select(func.count(Application.id)).where(*conditions)) or 0


async def _attempts_today(db: AsyncSession) -> int:
    """Forms started today, sent or not."""
    return await db.scalar(
        select(func.count(PrepareRequest.id)).where(
            PrepareRequest.started_at >= quota_day_start())
    ) or 0


async def _settle(db: AsyncSession) -> None:
    """Close the requests whose application the owner has resolved elsewhere, as in the tracker.

    Always the first statement of a change: its write lock makes the reads after it safe.
    """
    resolved = select(Application.id).where(Application.status.not_in(UNRESOLVED_STATUSES))
    sent = select(Application.id).where(
        Application.status.in_(POSSIBLY_SUBMITTED_STATUSES - {STATUS_NEEDS_VERIFICATION})
    )
    await db.execute(
        update(PrepareRequest)
        .where(or_(
            and_(PrepareRequest.status.in_(WAITING), PrepareRequest.application_id.in_(resolved)),
            and_(PrepareRequest.status == "failed", PrepareRequest.application_id.in_(sent)),
        ))
        .values(status="closed")
    )
    # No screen shows the answers of a closed request again, and they can be private.
    await db.execute(
        update(PrepareRequest)
        .where(PrepareRequest.status == "closed", PrepareRequest.new_answers != [])
        .values(new_answers=[])
    )


async def plan_next(db: AsyncSession, now: datetime) -> tuple[PrepareRequest | None, Pause | None]:
    """The request whose form may start now, or why none does. (None, None): nothing queued."""
    queued = list(await db.scalars(
        select(PrepareRequest).where(PrepareRequest.status == "queued")
        .order_by(func.coalesce(PrepareRequest.retry_priority, 0).desc(),
                  PrepareRequest.auto_picked, PrepareRequest.requested_at, PrepareRequest.id)
    ))
    if not queued:
        return None, None
    auto = await autopilot.load(db)
    if await db.scalar(select(PrepareRequest.id).where(PrepareRequest.status == "filling")):
        return None, Pause("filling", "JobPilot is filling a form.")
    if not auto.on:
        queued = [row for row in queued if row.retry_priority is None]
    if not auto.picks and not (queued := [row for row in queued if not row.auto_picked]):
        return None, Pause(
            "autopilot", "The jobs that JobPilot picked wait until it may pick jobs again.")
    if not queued:
        return None, Pause("autopilot", "Retries wait for Send.")
    if (opens := autopilot.opens_at(auto, now)) is not None:
        # At the Prepare level the owner is there for his own picks: they start at any hour.
        own = [] if auto.on else [row for row in queued if not row.auto_picked]
        if auto.works and not (queued := own):
            return None, Pause("hours", "Autopilot works during its active hours.", opens)
    if not auto.on and await waiting_tabs(db) >= (most := await tabs_max(db)):
        return None, Pause("tabs", _tabs_message(most))
    limit = await resolve_daily_limit(db)
    if await _used_today(db) >= limit:
        return None, Pause(
            "daily_limit", f"Today's limit of {limit} applications is reached.",
            quota_day_start() + timedelta(days=1),
        )
    if (attempts := await _attempts_today(db)) >= settings.ATTEMPTS_PER_DAY_MAX and not (
        queued := [row for row in queued if not row.auto_picked and row.retry_priority is None]
        # The owner's own still start.
    ):
        return None, Pause(
            "attempts", f"JobPilot started {attempts} forms today, its limit.",
            quota_day_start() + timedelta(days=1),
        )
    silent = await _silent_since(db)
    if silent is not None and silent + MODEL_PAUSE > now:
        if not (queued := [row for row in queued if not row.auto_picked and row.retry_priority is None]):
            return None, Pause("form_model", MODELS_SILENT, silent + MODEL_PAUSE)
    # A site whose sign-in is gone keeps its jobs in the queue until the owner signs in again.
    paused = choices.paused_sites()
    if paused and not (queued := [row for row in queued if site_of(row.apply_url) not in paused]):
        return None, Pause(
            "signed_out", "Sign in again in the JobPilot Chrome: ./jobpilot setup. The jobs wait.")
    stopped = await chrome_reader.objections()
    held = stopped.keys() & {site_of(row.apply_url) for row in queued}
    if held and not (queued := [row for row in queued if site_of(row.apply_url) not in stopped]):
        site = min(held, key=lambda name: stopped[name].until)
        return None, Pause(
            SITE_BLOCKED, sessions.objected(site, stopped[site].note) + ". Its jobs wait.",
            stopped[site].until)
    starts = {}
    for row in queued:
        if row.host not in starts:
            starts[row.host] = await next_start(db, row.host)
        if starts[row.host][0] <= now:
            return row, None
    until, blocked = min(starts.values())
    if blocked:
        return None, Pause(
            "site_blocked", "The site asked for a CAPTCHA or refused the page. JobPilot waits.",
            until,
        )
    return None, Pause("pace", "JobPilot waits between two forms, as a person would.", until)


async def _silent_since(db: AsyncSession) -> datetime | None:
    """When the last form ended, if no form model answered for it."""
    last = await db.scalar(
        select(PrepareRequest).where(PrepareRequest.finished_at.is_not(None))
        .order_by(PrepareRequest.finished_at.desc(), PrepareRequest.id.desc()).limit(1)
    )
    return last.finished_at if last is not None and NO_ANSWER in (last.reason or "") else None


async def next_request(db: AsyncSession, now: datetime) -> PrepareRequest | None:
    return (await plan_next(db, now))[0]


# ── The owner's requests ──────────────────────────────────────────────────────


async def enqueue(
    db: AsyncSession, match_ids: list[int], links: dict[int, str], *, auto_picked: bool = False,
    retry_priority: int | None = None,
) -> list[PrepareRequest]:
    """Queue the picked jobs: all of them, or none and a :class:`Refused`."""
    await _settle(db)
    try:
        return await _enqueue(db, list(dict.fromkeys(match_ids)), links, auto_picked, retry_priority)
    except BaseException:
        await db.rollback()
        raise


async def _enqueue(db: AsyncSession, match_ids, links, auto_picked, retry_priority=None):
    active_rows = await db.execute(
        select(PrepareRequest, JobMatch.job_id)
        .join(JobMatch, JobMatch.id == PrepareRequest.job_match_id)
        .where(PrepareRequest.status.in_(ACTIVE))
    )
    active = [(row, job_id) for row, job_id in active_rows]
    result, refused, without_link = [], {}, set()
    for match_id in match_ids:
        found = (await db.execute(
            select(JobMatch, Job).join(Job, Job.id == JobMatch.job_id)
            .where(JobMatch.id == match_id)
        )).first()
        if found is None:
            raise LookupError(f"Match {match_id} not found")
        job = found[1]
        given = (links.get(match_id) or "").strip()
        url = sanitize_url(given or job.apply_url or job.url or "")
        same = next((row for row, job_id in active if job_id == job.id), None)
        if same is not None:
            if same.status == "queued" and given and url and may_automate(url):
                same.apply_url, same.host = url, host_of(url)
            if not auto_picked and same.status == "queued":
                same.auto_picked = False  # Now the owner asked for it himself.
            if same not in result:
                result.append(same)
            continue
        if not url:
            refused.setdefault(NO_LINK, []).append(match_id)
            without_link.add(match_id)
        elif not may_automate(url):
            refused.setdefault(owner_message(url), []).append(match_id)
            without_link.add(match_id)
        elif any(posting_key(row.apply_url) == posting_key(url) for row, _ in active):
            refused.setdefault(SAME_LINK, []).append(match_id)
            without_link.add(match_id)
        elif (application := await blocking_application(db, match_id, url)) is not None:
            refused.setdefault(blocked_message(application), []).append(match_id)
        else:
            if not auto_picked and retry_priority is None:
                # begin() closes it when the retry starts. Taken back before, it stays pickable.
                await _drop_failed(db, job.id)
            row = PrepareRequest(job_match_id=match_id, apply_url=url, host=host_of(url),
                                 auto_picked=auto_picked, retry_priority=retry_priority)
            db.add(row)
            active.append((row, job.id))
            result.append(row)
    if refused:
        message, ids = next(iter(refused.items()))
        raise Refused(message, ids, needs_link=ids[0] in without_link)
    await db.commit()
    return result


async def _drop_failed(db: AsyncSession, job_id: int) -> None:
    matches = select(JobMatch.id).where(JobMatch.job_id == job_id)
    await db.execute(
        update(PrepareRequest)
        .where(PrepareRequest.status == "failed", PrepareRequest.job_match_id.in_(matches))
        .values(status="closed")
    )


async def close(db: AsyncSession, row: PrepareRequest, engine) -> None:
    """Take the request off the list, with its tab. The application keeps its state."""
    changes = update(PrepareRequest).where(
        PrepareRequest.id == row.id, PrepareRequest.status == row.status
    )
    failed = row.status == "failed"  # Read now: the update below changes it.
    if row.status == "filling":
        # A form that has started stops at its next step and ends its own row.
        engine.signal_cancel(row.job_match_id)
        changes = changes.where(PrepareRequest.started_at.is_(None))
    elif row.status in (*WAITING, "failed"):
        if await _confirmed(db, row) == "confirmed":
            return
        if not await close_tab(row.target_id):
            raise Refused(TAB_OPEN)
    await db.execute(changes.values(status="closed"))
    if failed:  # Its retry goes too: the owner is done with this job.
        job = select(JobMatch.job_id).where(JobMatch.id == row.job_match_id).scalar_subquery()
        await db.execute(delete(PrepareRequest).where(
            PrepareRequest.status == "queued",
            or_(PrepareRequest.auto_picked, PrepareRequest.retry_priority.is_not(None)),
            PrepareRequest.job_match_id.in_(select(JobMatch.id).where(JobMatch.job_id == job)),
        ))
    await db.commit()


async def release_not_sent(
    db: AsyncSession, application: Application, *, sure: bool = False,
) -> None:
    """The owner says that this application was not sent: a new attempt becomes possible.

    *sure*: he has looked at the tab after a :class:`Refused` that ``can_confirm``.
    """
    requests = list(await db.scalars(
        select(PrepareRequest).where(PrepareRequest.application_id == application.id)
    ))
    sure = sure or any(row.reason == PARKED for row in requests)  # That tab is closed.
    known = [row for row in requests if row.target_id]
    if not known and application.method != "manual" and not sure:
        raise Refused(TAB_UNKNOWN, can_confirm=True)
    for row in known:
        if not sure and await _looks_sent(row.target_id):
            raise Refused(TAB_CONFIRMS, can_confirm=True)
        # Left open, the old filled form could be sent beside the new one.
        if not await close_tab(row.target_id):
            raise Refused(TAB_OPEN)
    changed = await db.execute(
        update(Application)
        .where(Application.id == application.id, Application.status.in_(UNRESOLVED_STATUSES))
        .values(status="cancelled", applied_at=None, quota_reserved_at=None)
    )
    if not changed.rowcount:  # type: ignore[attr-defined]
        await db.rollback()
        raise Refused("This application has changed. Reload the page.")
    db.add(ApplicationEvent(
        application_id=application.id, event_type="cancelled", details="Not sent, says the user"
    ))
    await db.execute(
        update(PrepareRequest).where(PrepareRequest.application_id == application.id)
        .values(status="closed")
    )
    await db.execute(
        update(JobMatch)
        .where(JobMatch.id == application.job_match_id, JobMatch.status == "applying")
        .values(status="new")
    )
    await db.commit()


# ── Tabs ──────────────────────────────────────────────────────────────────────


class _Tab:
    """One tab of the JobPilot Chrome, reached alone: the owner's other tabs are not touched."""

    def __init__(self, port: int, target: dict):
        self.base, self.id = f"http://127.0.0.1:{port}/json", target["id"]
        self.ws = target["webSocketDebuggerUrl"]

    async def evaluate(self, script: str):
        from websockets.asyncio.client import connect

        async with asyncio.timeout(5):
            async with connect(self.ws, max_size=None) as connection:
                await connection.send(json.dumps({
                    "id": 1, "method": "Runtime.evaluate",
                    "params": {"expression": f"({script})()", "returnByValue": True},
                }))
                return json.loads(await connection.recv())["result"]["result"]["value"]

    async def close(self) -> None:
        await asyncio.to_thread(_get, f"{self.base}/close/{self.id}")


def _get(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=5) as response:
        return response.read()


def _chrome_tab(target_id: str) -> _Tab | None:
    endpoint = chrome.running_endpoint()
    if endpoint is None:
        if Path("/proc").is_dir() and chrome.my_chrome_pids(chrome.chrome_dir()):
            raise Refused(CHROME_SILENT)
        return None
    try:
        targets = json.loads(_get(f"http://127.0.0.1:{endpoint['port']}/json/list"))
    except (OSError, ValueError) as exc:
        raise Refused(CHROME_SILENT) from exc
    target = next((item for item in targets if item.get("id") == target_id), None)
    return _Tab(endpoint["port"], target) if target else None


async def find_tab(target_id: str | None):
    """The open tab, or None when it is closed. Refused when Chrome gives no answer."""
    from backend.applier.harness.runner import OWN_TABS

    if not target_id:
        return None
    page = OWN_TABS.get(target_id)
    if page is not None:
        return None if page.is_closed() else page
    return await asyncio.to_thread(_chrome_tab, target_id)


async def close_tab(target_id: str | None) -> bool:
    """Whether the tab is gone now."""
    try:
        tab = await find_tab(target_id)
        if tab is None:
            return True
        async with asyncio.timeout(10):
            await tab.close()
        for _ in range(10):
            if await find_tab(target_id) is None:
                return True
            await asyncio.sleep(0.2)
    except Exception as exc:  # noqa: BLE001 - an unknown tab counts as open
        logger.warning("Could not close a filled tab: %s", type(exc).__name__)
    return False


async def _probe(tab) -> dict:
    async with asyncio.timeout(5):
        raw = await tab.evaluate(PROBE_JS)
    return json.loads(raw) if isinstance(raw, str) else raw


async def _looks_sent(target_id: str | None) -> bool:
    """Whether the tab has the words of a confirmation. Enough to ask, not to decide."""
    try:
        tab = await find_tab(target_id)
        page = await _probe(tab) if tab is not None else {}
    except Exception:  # noqa: BLE001 - closing the tab will tell
        return False
    return not page.get("form") and classify_page(
        text=str(page.get("text", "")), invalid_count=0, url=""
    ).outcome == "confirmed"


async def close_tabs_of(db: AsyncSession, application_id: int) -> None:
    """The tracker gave this application up: its filled form must not stay open."""
    for target_id in list(await db.scalars(
        select(PrepareRequest.target_id).where(PrepareRequest.application_id == application_id)
    )):
        await close_tab(target_id)


async def _confirmed(db: AsyncSession, row: PrepareRequest) -> str:
    """Read the tab once: confirmed, open, closed or unreadable. Only the first changes a state."""
    target = row.target_id
    saved = row.receipt_baseline or {}
    if (row.application_id and saved.get("application") == row.application_id
            and isinstance(saved.get("observed"), str) and saved["observed"]):
        if await mark_submitted(db, row.application_id, source="destination", evidence=saved["observed"]):
            await db.commit()
            return "confirmed"
        # A concurrent resolution changed no row here. Rolling back would
        # expire every other request in the recovery loop.
        await db.commit()
        return "open"
    if not target:
        return "unreadable"
    try:
        tab = await find_tab(target)
        if tab is None:
            return "closed"  # No proof of anything: the owner may have sent it first.
        page = await _probe(tab)
    except Exception:  # noqa: BLE001 - an open dialog, or a page that is loading
        return "unreadable"
    if page.get("form") or page.get("invalid") or row.application_id is None:
        return "open"
    baseline = row.receipt_baseline
    url, text = str(page.get("url", "")), str(page.get("text", ""))
    if baseline is None:
        from backend.applier.receipts import named_receipt

        company = await db.scalar(select(Job.company).join(
            JobMatch, JobMatch.job_id == Job.id).where(JobMatch.id == row.job_match_id))
        if not named_receipt(url, row.apply_url, company or "", text):
            return "open"
        evidence = "The posting shows a receipt naming this employer."
    else:
        if (baseline.get("target") != target or not baseline.get("host")
                or baseline["host"] != host_of(url) or "phrases" not in baseline):
            return "open"
        from backend.applier.receipts import linkedin_id

        if (posting := linkedin_id(row.apply_url)) and linkedin_id(url) not in ("", posting):
            return "open"
        check = classify_page(text=text, invalid_count=0, url=url, before_text=baseline["phrases"])
        if check.outcome != "confirmed":
            return "open"
        evidence = check.evidence
    if not await mark_submitted(
        db, row.application_id, source="destination", evidence=evidence
    ):
        await db.commit()
        return "open"
    await db.commit()
    return "confirmed"


async def check_waiting(db: AsyncSession) -> list[dict]:
    """Read each waiting tab once, when the owner comes back to JobPilot."""
    await _settle(db)
    await db.commit()
    rows = list(await db.scalars(
        select(PrepareRequest)
        .outerjoin(Application, Application.id == PrepareRequest.application_id)
        .where(_UNANSWERED)
        .order_by(PrepareRequest.id)
    ))
    return [{"id": row.id, "outcome": await _confirmed(db, row)} for row in rows]


# ── The engine's side ─────────────────────────────────────────────────────────


async def check_start(match_id: int, apply_url: str, *, fills: bool = True) -> None:
    """Raise :class:`Refused` when this job, or one more filled tab, must not start.

    The engine asks while it owns the job: the check of a route can be overtaken.
    """
    async with database.AsyncSessionLocal() as db:
        await _settle(db)
        await db.commit()
        earlier = await blocking_application(db, match_id, apply_url)
        if earlier is not None:
            raise Refused(blocked_message(earlier))
        if fills and apply_url and not may_automate(apply_url):
            raise Refused(owner_message(apply_url))
        if fills and (stop := (await chrome_reader.objections()).get(site := site_of(apply_url))):
            raise Refused(sessions.objected(site, stop.note) + ".")
        if fills and not (await autopilot.load(db)).on and await waiting_tabs(db) >= (most := await tabs_max(db)):
            raise Refused(_tabs_message(most))


async def begin(
    match_id: int, apply_url: str, request_id: int | None, application_id: int
) -> int | None:
    """Mark this form as started, whoever asked for it. The engine holds the form lock.

    None for a match that is not in the database. Raises :class:`Refused` when it must not start.
    """
    async with database.AsyncSessionLocal() as db:
        await _settle(db)
        job_id = await db.scalar(select(JobMatch.job_id).where(JobMatch.id == match_id))
        if job_id is None:
            return None
        matches = select(JobMatch.id).where(JobMatch.job_id == job_id)
        rows = list(await db.scalars(
            select(PrepareRequest).where(PrepareRequest.job_match_id.in_(matches))
        ))
        # "Apply" on a job that waits in the queue takes its place there.
        row = next((r for r in rows if r.status in ACTIVE), None)
        if row is None and request_id is None:
            row = PrepareRequest(
                job_match_id=match_id, apply_url=apply_url, host=host_of(apply_url))
            db.add(row)
        elif (
            row is None
            or row.status != ("queued" if request_id is None else "filling")
            or request_id not in (None, row.id)
        ):
            raise Refused("This job is already being prepared, or was taken off the list.")
        old_tabs = [
            old.target_id for old in await db.scalars(
                select(PrepareRequest).where(PrepareRequest.target_id.is_not(None)))
            if old is not row and (
                old in rows or posting_key(old.apply_url) == posting_key(apply_url))
        ]
        row.job_match_id, row.apply_url, row.host = match_id, apply_url, host_of(apply_url)
        row.status, row.started_at, row.finished_at = "filling", naive_utc_now(), None
        row.reason = row.target_id = row.receipt_baseline = None
        row.application_id = application_id
        await _drop_failed(db, job_id)
        # The questions of an earlier attempt do not belong to this one.
        await db.execute(
            update(OpenQuestion)
            .where(OpenQuestion.job_match_id.in_(matches), OpenQuestion.status == "open")
            .values(status="dropped")
        )
        await db.commit()  # A slow Chrome must not hold the database.
        for target_id in old_tabs:
            if not await close_tab(target_id):
                row.status, row.reason = "failed", TAB_OPEN
                row.finished_at = naive_utc_now()
                await db.commit()
                raise Refused(TAB_OPEN)
        return row.id


def waiting_for(row: PrepareRequest) -> Literal["signin", "captcha"] | None:
    """What the owner does first in the tab. The words are the form driver's own."""
    if row.status == "needs_owner" and "Sign-in needed on " in (row.reason or ""):
        return "signin"
    if row.status == "needs_owner" and "Complete the CAPTCHA in the open tab." in (
        row.reason or ""
    ):
        return "captcha"
    return None


async def finish(request_id: int, status: str, message: str) -> None:
    """Give the request its end state; the form driver may have written a finer one."""
    async with database.AsyncSessionLocal() as db:
        row = await db.get(PrepareRequest, request_id)
        if row is None:
            return
        if row.status == "filling" and status in {
                RESULT_AWAITING_USER, RESULT_NEEDS_VERIFICATION} and (
                (await autopilot.load(db)).on):
            # Its own end was not saved, and nobody is asked: what is not known counts as sent.
            row.status, row.reason, row.finished_at = "failed", MAYBE_SENT, naive_utc_now()
            await db.commit()
        elif row.status == "filling" or status == RESULT_FAILED:
            row.status = {
                RESULT_AWAITING_USER: "needs_owner",
                RESULT_NEEDS_VERIFICATION: "needs_owner",
                RESULT_CONFIRMED: "closed",
                RESULT_CANCELLED: "closed",
            }.get(status, "failed")
            row.reason = message
            row.finished_at = row.finished_at or naive_utc_now()
            await db.commit()
        target_id = row.target_id
        # Behind a sign-in or a CAPTCHA the form has not been seen yet: the page after it can
        # list other applications.
        seen = row.status in WAITING and waiting_for(row) is None
    if seen and target_id:
        try:
            tab = await find_tab(target_id)
            page = await _probe(tab) if tab is not None else {}
            if page.get("form"):
                async with database.AsyncSessionLocal() as db:
                    await db.execute(update(PrepareRequest).where(
                        PrepareRequest.id == request_id, PrepareRequest.target_id == target_id,
                        PrepareRequest.status.in_(WAITING), PrepareRequest.receipt_baseline.is_(None)
                    ).values(receipt_baseline=receipt_baseline(
                        target_id, host_of(page["url"]), page["text"])))
                    await db.commit()
            if tab is not None:
                await tab.evaluate(_HANDED_JS)
        except Exception as exc:  # noqa: BLE001 - the owner is asked instead
            logger.info("Could not read the tab handed over: %s", type(exc).__name__)


# ── Background work ───────────────────────────────────────────────────────────


async def prepare_tick() -> None:
    """Fill one form if one may start. Failures never escape into the scheduler."""
    from backend.main import app

    try:
        async with database.AsyncSessionLocal() as db:
            wanted = await _day_goes_on(db)
        await keep_awake(wanted)
    except Exception as exc:  # noqa: BLE001 - a comfort: the forms go on without it
        logger.warning("Prepare queue: could not keep the computer awake: %s", type(exc).__name__)
    try:
        await _tick(app)
    except Exception as exc:  # noqa: BLE001 - the text could hold the owner's data
        logger.warning("Prepare queue: tick could not finish: %s", type(exc).__name__)


async def _day_goes_on(db: AsyncSession) -> bool:
    """Whether JobPilot may still start a form by itself today, so the computer must not sleep.

    Also while no job is left: then the day's search brings the next ones.
    """
    auto = await autopilot.load(db)
    return (
        auto.on and auto.picks and autopilot.opens_at(auto, naive_utc_now()) is None
        and await _used_today(db) < await resolve_daily_limit(db)
        and await _attempts_today(db) < settings.ATTEMPTS_PER_DAY_MAX
    )


async def _reopen_chrome() -> None:
    """Open the JobPilot Chrome for reading postings, when it is not running."""
    global _chrome_try_after
    if time.monotonic() < _chrome_try_after:
        return
    if settings.JOBPILOT_CHROME_VIEW_URL:
        return
    if await asyncio.to_thread(chrome.running_endpoint) is not None:
        return
    _chrome_try_after = time.monotonic() + 600
    if chrome.my_chrome_pids(chrome.chrome_dir()):
        return
    try:
        await asyncio.to_thread(chrome.ensure_chrome_running, chrome.chrome_dir())
    except Exception as exc:  # noqa: BLE001 - the text holds a path
        logger.warning("Prepare queue: could not reopen Chrome: %s", type(exc).__name__)


async def _tick(app) -> None:
    global _stopped
    engine = getattr(app.state, "apply_engine", None)
    if engine is None or engine.busy:
        return
    async with database.AsyncSessionLocal() as db:
        # No form runs now: a row that still says so lost its end to a failed write.
        await mark_interrupted(db)
        await _settle(db)
        await db.commit()
        await autopilot.withdraw(db)
        auto = await autopilot.load(db)
        if auto.on:
            from backend.applier.receipts import reconcile

            await _end_picked(db)
            try:
                await reconcile(db, app, active=autopilot.opens_at(auto, naive_utc_now()) is None)
            except Exception as exc:  # noqa: BLE001 - unrelated forms must still run
                await db.rollback()
                logger.warning("Receipt check failed: %s", type(exc).__name__)
        if auto.works and autopilot.opens_at(auto, naive_utc_now()) is None:
            await _reopen_chrome()
            if auto.picks or auto.on:
                await autopilot.pick(db, await _room(db), only_manual=not auto.picks, retry_forms=auto.on)
        row, pause = await plan_next(db, naive_utc_now())
        if row is not None:
            pause = _stopped = await _obstacle() or (
                await _models_silent(db) if row.auto_picked or row.retry_priority else None)
        if row is None or pause is not None:
            if pause is None or pause.reason != "pace":
                await _daily_alert(db)
            return
        # Two ticks, or the owner's Close at this moment: only one of them gets the row.
        claimed = await db.execute(
            update(PrepareRequest)
            .where(PrepareRequest.id == row.id, PrepareRequest.status == "queued")
            # Record an automatic attempt even when it fails before opening
            # Chrome. A hand pick still keeps its original application link.
            .values(status="filling", started_at=None,
                    driver_revision=autopilot.DRIVER_REVISION if auto.on else None)
        )
        await db.commit()
        if claimed.rowcount:  # type: ignore[attr-defined]
            await db.refresh(row)  # The owner may have changed the link in the meantime.
            await _fill(db, app, engine, row.id, row.job_match_id, row.apply_url)


async def _room(db: AsyncSession) -> int:
    """How many more jobs autopilot may queue today, by the daily limit and the attempts cap."""
    # What waits for the owner's sign-in, or for a site that objected, does not start, so it
    # takes no room.
    paused = choices.paused_sites() | set(await chrome_reader.objections())
    queued = sum(site_of(url) not in paused for url in await db.scalars(
        select(PrepareRequest.apply_url).where(PrepareRequest.status == "queued")))
    return min(
        await resolve_daily_limit(db) - await _used_today(db) - queued,
        settings.ATTEMPTS_PER_DAY_MAX - await _attempts_today(db) - queued,
    )


_ROUTES = Path("/proc/net")


def _offline() -> bool:
    """Whether the computer has no way to the internet, as in the seconds after a sleep.

    Only Linux tells it here. A lost line behind the router is not seen.
    """
    seen = False
    for name, column, anywhere, device in (
            ("route", 1, "00000000", 0), ("ipv6_route", 0, "0" * 32, -1)):
        try:
            lines = (_ROUTES / name).read_text(encoding="ascii").splitlines()
        except (OSError, ValueError):
            continue
        seen = True
        for words in map(str.split, lines):
            if words and words[column] == anywhere and words[device] != "lo":
                return False
    return seen


async def _obstacle() -> Pause | None:
    """What every form needs. Without it the requests keep their place instead of failing."""
    from backend.applier.harness.form_config import (
        LOCAL_ONLY_HINT,
        form_driver_enabled,
        form_models,
        load_form_config,
    )

    if not await form_driver_enabled():
        return Pause("form_model", "Choose a form model in Settings first.")
    if _offline():
        return Pause("chrome", "This computer has no internet connection. JobPilot waits for it.")
    config = await load_form_config()
    if config.mode == "local":  # In "auto", Claude takes over.
        problem = ""
        try:
            local = form_models(config)[0]
        except ValueError as exc:  # its messages never repeat the address
            return Pause("form_model", f"The address of your form model cannot be used: {exc}. "
                         "Correct it under Settings, Form model, or choose Automatic there.")
        try:
            try:
                async with asyncio.timeout(20):
                    if config.model not in await local.served_models():
                        problem = "Your model server does not offer the chosen form model."
            finally:
                await local._client.close()
        except Exception:  # noqa: BLE001 - the text can hold the server's address
            problem = "Your local form model does not answer."
        if problem:
            return Pause(
                "form_model", f"{problem} {LOCAL_ONLY_HINT} JobPilot tries again by itself.")
    try:
        await asyncio.to_thread(chrome.ensure_chrome_running, chrome.chrome_dir())
    except Exception as exc:  # noqa: BLE001 - the text holds a path
        logger.warning("Prepare queue: no JobPilot Chrome: %s", type(exc).__name__)
        return Pause("chrome", "The JobPilot Chrome could not be started. JobPilot tries again.")
    return None


async def _models_silent(db: AsyncSession) -> Pause | None:
    """After a form for which no model answered, a model has to answer a small question first:
    an outage of hours, such as a used-up allowance, would else cost a form every half hour."""
    from backend.applier.harness.form_config import load_form_config, usable_models

    global _models_asked_after
    if await _silent_since(db) is None:
        return None
    if time.monotonic() >= _models_asked_after:
        try:
            models = usable_models(await load_form_config())[0]
        except ValueError:
            models = []
        for model in models:
            try:
                with usage.purpose("connection test"):
                    await ask(model, "Say that you are ready.", _Ready, timeout=45)
                return None
            except (LLMJSONError, *NO_REPLY):
                continue
            finally:
                if (client := getattr(model, "_client", None)) is not None:
                    await client.close()
        _models_asked_after = time.monotonic() + MODEL_PAUSE.total_seconds()
    return Pause("form_model", MODELS_SILENT)


class _Ready(BaseModel):
    ready: bool


class _NotNow(Exception):
    """This form goes back to the queue: nothing was opened."""


async def _fill(db: AsyncSession, app, engine, request_id: int, match_id: int, apply_url) -> None:
    from backend.api import applications
    from backend.api.applications import ApplyRequest, application_inputs
    from backend.applier import tailor
    from backend.applier.engine import ApplyMode
    from backend.latex.artifacts import ArtifactError

    end, reason = "failed", ""
    try:
        unattended = (await autopilot.load(db)).on
        if not may_automate(apply_url):
            reason = owner_message(apply_url)
            if unattended:
                reason = NOT_SENT + reason.partition(". ")[0] + "."
        elif (application := await blocking_application(db, match_id, apply_url)) is not None:
            reason = (MAYBE_SENT if unattended and application.status in UNRESOLVED_STATUSES
                      else blocked_message(application))
        else:
            mode = ApplyMode.AUTO if unattended else ApplyMode.ASSISTED
            # The CV adapted to this job when it passed every check, else the base CV.
            choice = await tailor.choose_cv(db, app, match_id, request_id, applications.DATA_DIR)
            await db.execute(
                update(PrepareRequest).where(PrepareRequest.id == request_id)
                .values(cv_note=choice.note or None))
            await db.commit()
            # The CV can take minutes: the owner may have paused or lowered the level meanwhile.
            if not (await autopilot.load(db)).picks and await db.scalar(
                select(PrepareRequest.auto_picked).where(PrepareRequest.id == request_id)
            ):
                end = "queued"
                raise _NotNow
            wanted = ApplyRequest(
                method=mode.value, cv_document_id=choice.cv_document_id,
                use_base_cv=choice.use_base_cv, letter_document_id=choice.letter_document_id,
            ) if choice.explicit else ApplyRequest(method=mode.value)
            applicant, cv_pdf, letter_pdf = await application_inputs(
                match_id, wanted, db, SimpleNamespace(app=app)
            )
            result = await engine.apply(
                job_match_id=match_id, mode=mode, db=db, apply_url=apply_url,
                applicant=applicant, cv_pdf=cv_pdf, letter_pdf=letter_pdf, request_id=request_id,
                unattended=unattended,
            )
            reason = result.message
            if result.status == RESULT_CANCELLED:
                end = "queued"  # Not its turn after all, and nothing was opened.
            elif result.status == RESULT_FAILED and (
                    _signed_out(apply_url, reason) or await _objected(apply_url, reason)):
                await _back_to_queue(db, request_id)
    except _NotNow:
        pass
    except ArtifactError as exc:
        reason = str(exc)
    except Exception as exc:  # noqa: BLE001 - the text could hold the owner's data
        logger.warning("Prepare queue: a form could not start: %s", type(exc).__name__)
        reason = "JobPilot could not start this form."
    # Only a form that never started is still "filling" without a start time.
    await db.rollback()
    await db.execute(
        update(PrepareRequest)
        .where(PrepareRequest.id == request_id, PrepareRequest.status == "filling",
               PrepareRequest.started_at.is_(None))
        .values(status=end, reason=reason if end == "failed" else None,
                **({"finished_at": naive_utc_now()} if end == "failed" else {}))
    )
    await db.commit()


def _signed_out(apply_url: str, message: str) -> bool:
    """Whether the form stopped before any page, because the site's session is gone."""
    site = site_of(apply_url)
    return site in choices.paused_sites() and message.endswith(sessions.gone(site) + ".")


async def _objected(apply_url: str, message: str) -> bool:
    """Whether the form stopped because the site objected, and the stop is in force: without
    it the job would open the site again at once."""
    site = site_of(apply_url)
    stop = (await chrome_reader.objections()).get(site)
    return stop is not None and message.endswith(sessions.objected(site, stop.note) + ".")


async def _back_to_queue(db: AsyncSession, request_id: int) -> None:
    """The job that found its site paused keeps its place, like the others of that site."""
    await db.rollback()
    await db.execute(
        update(PrepareRequest)
        .where(PrepareRequest.id == request_id, PrepareRequest.status == "failed")
        .values(status="queued", reason=None, started_at=None, finished_at=None,
                target_id=None, application_id=None)
    )
    await db.commit()


async def pause_now(db: AsyncSession) -> Pause | None:
    """Why the queue stands still, for the screen."""
    from backend.applier.harness.form_config import form_driver_enabled

    row, pause = await plan_next(db, naive_utc_now())
    if row is not None and not await form_driver_enabled():
        return Pause("form_model", "Choose a form model in Settings first.")
    return _stopped if row is not None else pause


def _count(number: int, one: str, many: str) -> list[str]:
    return [f"{number} {one if number == 1 else many}"] if number else []


async def _daily_alert(db: AsyncSession) -> None:
    """One summary a day, in the daytime, and only when something new waits. Counts, no names.

    At Send there is no hand-off.
    """
    from backend.monitor.notify import notify_text

    if (await autopilot.load(db)).on:
        return

    global _alert_after
    local = datetime.now().astimezone()
    if not settings.NTFY_URL or not 8 <= local.hour < 21 or time.monotonic() < _alert_after:
        return
    midnight = local.replace(hour=0, minute=0, second=0, microsecond=0)
    last = await db.scalar(
        select(func.max(ApplicationEvent.event_date))
        .where(ApplicationEvent.event_type == DAILY_ALERT)
    )
    if last is not None and last >= midnight.astimezone(timezone.utc).replace(tzinfo=None):
        return
    waiting = list(await db.scalars(
        select(PrepareRequest)
        .where(PrepareRequest.status.in_(WAITING), PrepareRequest.application_id.is_not(None))
        .order_by(PrepareRequest.finished_at.desc())
    ))
    newest = waiting[0].finished_at if waiting else None
    # Ten minutes: an owner who sits at the screen needs no message.
    if newest is None or newest > naive_utc_now() - timedelta(minutes=10) or (
        last is not None and newest <= last
    ):
        return
    questions = await db.scalar(
        select(func.count(OpenQuestion.id)).where(
            OpenQuestion.status == "open",
            OpenQuestion.job_match_id.in_([row.job_match_id for row in waiting]),
        )
    ) or 0
    ready = sum(row.status == "ready" for row in waiting)
    text = ", ".join(
        _count(ready, "form ready", "forms ready")
        + _count(len(waiting) - ready, "form to finish", "forms to finish")
        + _count(questions, "question", "questions")
    )
    if await notify_text("JobPilot", text, wait=True) is not False:
        db.add(ApplicationEvent(
            application_id=waiting[0].application_id, event_type=DAILY_ALERT, details=text
        ))
        await db.commit()
    else:
        _alert_after = time.monotonic() + 600


async def mark_interrupted(db: AsyncSession) -> int:
    """Requests left "filling" by a restart: claimed but unstarted go back to "queued";
    the others become "failed". Commits; releases no application.

    A possible submission keeps blocking the job, including after a restart.
    """
    await db.execute(
        update(PrepareRequest).where(
            PrepareRequest.status == "filling", PrepareRequest.started_at.is_(None))
        .values(status="queued", reason=None)
    )
    changed = await db.execute(
        update(PrepareRequest).where(PrepareRequest.status == "filling")
        .values(status="failed", reason="interrupted", finished_at=naive_utc_now())
    )
    await db.commit()
    return changed.rowcount  # type: ignore[attr-defined]


__all__ = [
    "Pause", "Refused", "begin", "blocking_application", "check_start", "check_waiting",
    "close", "enqueue",
    "finish", "mark_interrupted", "next_request", "next_start", "pause_now", "prepare_tick",
    "release_not_sent",
]
