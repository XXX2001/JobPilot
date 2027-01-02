"""Independent, positive evidence for an application with an uncertain outcome.

The queue never infers non-submission here. In particular a list can be incomplete
and mail can be filtered, late or absent. No model is asked to interpret a receipt.
"""

from __future__ import annotations

import logging
import re
import time
from datetime import timedelta
from email.utils import parseaddr
from urllib.parse import urlsplit

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.applier import STATUS_NEEDS_VERIFICATION
from backend.applier.harness.mailbox import _registrable_domain
from backend.applier.harness.outcome import MAYBE_SENT
from backend.applier.recorder import mark_submitted
from backend.applier.verification import classify_page
from backend.gmail import mailbox_tracking
from backend.models import Application, Job, JobMatch, PrepareRequest, UserProfile
from backend.models.gmail import ApplicationCorrespondence, GmailMessage
from backend.utils.time import naive_utc_now

logger = logging.getLogger(__name__)
_next_list_read = 0.0
_LIST_GAP = 3600
_MAIL_WINDOW = timedelta(days=2)
_RECEIPT = re.compile(
    r"\b(?:your application (?:was |has been )?(?:successfully )?(?:received|submitted|sent)"
    r"|we(?:['’]ve| have)? received your application|thank you for applying"
    r"|votre candidature (?:a (?:bien )?été )?(?:bien )?(?:reçue|envoyée|transmise|enregistrée|prise en compte)"
    r"|nous avons (?:bien )?reçu votre candidature|merci d['’]avoir postulé"
    r"|vielen dank für ihre bewerbung)\b", re.I)
_CONFLICT = re.compile(
    r"\b(?:if|when|once|not|failed|error|draft|incomplete|verify|finish|please complete|"
    r"si|lorsque|pas|erreur|échec|brouillon|incomplète|finalisez|complétez|"
    r"wenn|nicht|fehler|entwurf)\b|[«“\"]", re.I)


def linkedin_id(url: str) -> str:
    """Only the posting itself, never a search, a tracking parameter or a lookalike."""
    try:
        parts = urlsplit(url)
        if parts.scheme == "https" and parts.hostname in {"www.linkedin.com", "linkedin.com"} and (
                parts.port in (None, 443) and not parts.username):
            match = re.fullmatch(r"/jobs/view/(?:[^/]+-)?([0-9]+)/?", parts.path)
            return match[1] if match else ""
    except ValueError:
        pass
    return ""


def named_receipt(url: str, original: str, company: str, text: str) -> bool:
    """Legacy tab without a baseline. Require both the posting ID and the named recipient."""
    number = linkedin_id(original)
    if not number or linkedin_id(url) != number or not company.strip():
        return False
    return any(re.fullmatch(
        r"(?:Your application was sent to |Votre candidature a été envoyée à )"
        + re.escape(company.strip()) + r"[.!]?", line.strip(), re.I)
        for line in text.splitlines()) and not _CONFLICT.search(text)


def _mail_for(message: GmailMessage, applications: list[mailbox_tracking.Tracked]) -> int | None:
    """Require one recent application matching the sender, employer, title and receipt."""
    if message.category not in ("ats_ack", "unknown", None):
        return None
    address = parseaddr(message.from_address)[1]
    if "@" not in address or address.rsplit("@", 1)[-1].lower() != message.from_domain.lower():
        return None
    domain = _registrable_domain(message.from_domain.lower())
    if not domain:
        return None
    text = " ".join(f"{message.subject or ''} {message.snippet or ''}".split())
    if (not _RECEIPT.search(text) or _CONFLICT.search(text)
            or classify_page(text=text, invalid_count=0, url="").outcome != "confirmed"):
        return None
    hits = []
    for app in applications:
        if not app.sent_at <= message.received_at <= app.sent_at + _MAIL_WINDOW:
            continue
        if not (domain in app.domains or mailbox_tracking._mail_system(domain) in app.systems
                or mailbox_tracking._board(domain) in app.boards):
            continue
        if (app.names(text) and app.has_title(text)
                and re.search(rf"(?<!\w){re.escape(' '.join(app.title.split()))}(?!\w)", text, re.I)):
            hits.append(app.id)
    return hits[0] if len(hits) == 1 else None


async def _from_mail(db: AsyncSession, pending: set[int]) -> None:
    profile = await db.get(UserProfile, 1)
    if not profile or not profile.email:
        return
    now = naive_utc_now()
    applications = await mailbox_tracking.open_applications(db, now)
    since = min((app.sent_at for app in applications if app.id in pending), default=now)
    messages = await db.scalars(select(GmailMessage).where(
        GmailMessage.account_email == profile.email,
        GmailMessage.received_at.between(since, now)))
    for message in messages:
        number = _mail_for(message, applications)
        if not number or number not in pending:
            continue
        if await db.scalar(select(ApplicationCorrespondence.id).where(
                ApplicationCorrespondence.message_id == message.id,
                ApplicationCorrespondence.application_id != number)):
            continue
        if await mark_submitted(db, number, source="destination", evidence=(
                f"Email receipt #{message.id} matched the form site, employer and job title.")):
            pending.remove(number)
    await db.commit()


async def reconcile(db: AsyncSession, app, *, active: bool) -> None:
    """Read cached mail and, at most hourly, the site's own signed-in list."""
    global _next_list_read
    rows = (await db.execute(
        select(Application.id, func.coalesce(PrepareRequest.apply_url, Job.apply_url, Job.url))
        .join(JobMatch, JobMatch.id == Application.job_match_id)
        .join(Job, Job.id == JobMatch.job_id)
        .outerjoin(PrepareRequest, PrepareRequest.application_id == Application.id)
        .where(Application.status == STATUS_NEEDS_VERIFICATION, or_(
            PrepareRequest.status.in_(("failed", "closed")),
            and_(PrepareRequest.id.is_(None), Application.method != "manual",
                 Application.notes.like(f"{MAYBE_SENT}%")),
        )))).all()
    if not rows:
        return
    pending = {number for number, _ in rows}
    await _from_mail(db, pending)
    jobs = {number: linkedin_id(link) for number, link in rows if number in pending}
    if not active or not any(jobs.values()) or time.monotonic() < _next_list_read:
        return
    # The long-lived reader also owns site objections not yet written to disk.
    plan = getattr(getattr(app, "state", None), "search_plan", None)
    if plan is None:
        return
    try:
        applied = await plan.chrome.applied_jobs()
    except Exception as exc:  # noqa: BLE001 - optional evidence must never hold up a form
        logger.info("Application list unavailable: %s", type(exc).__name__)
        applied = set()
    if applied is None:
        return
    _next_list_read = time.monotonic() + _LIST_GAP
    for number, posting in jobs.items():
        if posting and posting in applied:
            await mark_submitted(db, number, source="destination", evidence=(
                f"LinkedIn shows a submitted application for posting {posting}."))
    await db.commit()
