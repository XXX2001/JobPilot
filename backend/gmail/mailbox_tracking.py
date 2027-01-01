# pyright: reportPrivateUsage=false
"""Employers' replies, read from the mail list of the JobPilot Chrome.

A second source of mail rows beside the Gmail connection (sync.py), for an owner who has
not connected it. chrome_list.py reads the list; this module says which rows may belong to
an application that was sent, stores those like the connection does, attaches a row to
its application when the sender proves it, and sends the "employer answered" alert.

Off until the owner switches it on. Idle while the Gmail connection exists.
"""

from __future__ import annotations

import logging
import re
import unicodedata
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from types import MappingProxyType
from typing import TYPE_CHECKING, Literal

from fastapi import FastAPI
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.ws import manager
from backend.api.ws_models import GmailMessageReceived
from backend.applier.harness.mailbox import _registrable_domain, _system
from backend.applier.site_policy import _GENUINE
from backend.browser import choices
from backend.browser.quiet import HANDED_OVER_MINUTES, busy, handed_over, until_stopped
from backend.browser.quiet import running_chrome as _chrome
from backend.config import settings
from backend.database import AsyncSessionLocal
from backend.gmail.chrome_list import ListRead, NotReadable, Row, read_list
from backend.gmail.classifier_heuristics import (
    Category,
    about_an_application,
    classify,
    job_advert,
)
from backend.gmail.sync import ALERT_TEXT, store_mail
from backend.models.application import Application, ApplicationEvent
from backend.models.assist import PrepareRequest
from backend.models.gmail import ApplicationCorrespondence, GmailCredential
from backend.models.job import Job, JobMatch
from backend.models.user import UserProfile
from backend.monitor.notify import notify_text
from backend.utils.time import naive_utc_now

if TYPE_CHECKING:
    from playwright.async_api import BrowserContext

logger = logging.getLogger(__name__)

TICK_SECONDS = 60  # how often the job looks whether a read is due; a read is much rarer
NOT_READABLE = "mailbox not readable: sign in again with ./jobpilot setup"
# Shown beside the switch in Settings: what the owner agrees to.
READS = (
    "JobPilot opens a tab of its own in the JobPilot Chrome, at most every "
    "{minutes} minutes. It waits while a form is being filled, while a form waits for your "
    "sign-in, CAPTCHA or press, during the first {handed} minutes after a form was left to "
    "you, and while a link to a tab is open on your phone. It first asks Gmail which of the "
    "accounts signed in to this Chrome has your address, then reads the list of a Gmail "
    "search for mail since your oldest open application: sender name and address, subject, "
    "preview line, date and whether the mail is unread. It opens no mail and changes nothing "
    "in the mailbox. A row is kept only when it speaks of an application and its sender is "
    "the site, the application system or the job board of an application you sent, or names "
    "that employer. Every other row is dropped at once: it is not stored, not written to a "
    "log and not sent anywhere. The rows are sorted on this computer, without a model."
)
# An application that an employer may still answer.
OPEN_STATUSES = ("applied", "needs_verification", "interview", "offer")
ALERT_CATEGORIES = frozenset({"interview_invite", "offer", "info_request"})
# Links that a domain of the form itself stands for. Only these ring the phone.
_PROVING = frozenset({"sender_domain", "application_system"})
OTHER_MAILBOX = "this mailbox is not the address on your applications: answers may arrive elsewhere"
# What may follow a company's name in its own domain, and a system's name in the domain
# that sends its mail. Words such as "careers" are what a look-alike is made of.
_AFTER_A_COMPANY = frozenset(
    {"", "group", "groupe", "corp", "france", "global", "international", "tech", "labs", "hq"}
)
_AFTER_A_SYSTEM = frozenset(
    {"mail", "mails", "email", "emails", "mailer", "notifications", "notify", "app", "hq"}
)
# Mail may leave just before the application is recorded as sent, never long before.
_BEFORE_SENDING = timedelta(hours=1)
# After a read that a form interrupted, or a Chrome that could not be reached.
_RETRY_MINUTES = 5
_BUSY_POLL_S = 0.5
# Domains that send the mail of an application system and serve none of its pages.
_MAIL_ONLY = {"greenhouse-mail.io": "greenhouse", "workablemail.com": "workable"}
# Anybody has an address there: the domain says nothing about an employer.
_MAILBOX_PROVIDERS = frozenset(
    {
        "gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "hotmail.fr", "live.com",
        "live.fr", "yahoo.com", "yahoo.fr", "icloud.com", "proton.me", "protonmail.com",
        "orange.fr", "wanadoo.fr", "free.fr", "sfr.fr", "laposte.net", "gmx.com", "gmx.de",
        "gmx.fr", "web.de", "aol.com", "msn.com", "me.com", "mail.com",
    }
)
# A form can pass through a sign-in page of these: their other mail is not the employer's.
_NOT_A_SITE = _MAILBOX_PROVIDERS | {
    "google.com", "microsoft.com", "microsoftonline.com", "apple.com", "facebook.com",
    "github.com", "okta.com", "auth0.com", "franceconnect.gouv.fr",
}
_LEGAL_FORM = re.compile(
    r"[\s,]+(?:s\.?a\.?s\.?u?|s\.?a\.?r\.?l|s\.?a|gmbh|ag|se|inc|ltd|llc|corp|plc|b\.?v|n\.?v)"
    r"\.?$",
    re.I,
)
_LABEL = {
    "interview_invite": "an interview invitation",
    "offer": "an offer",
    "rejection": "a rejection",
    "info_request": "a request for more information",
    "ats_ack": "a confirmation",
}


# ── Which rows belong to an application ───────────────────────────────────────


def _mail_system(domain: str) -> str:
    """The application system that sends from this registered domain; empty for any other."""
    return _system(domain) or _MAIL_ONLY.get(domain, "")


def _board(domain: str) -> str:
    """The job board that owns this registered domain; a look-alike name is not one."""
    return next((site for site, domains in _GENUINE.items() if domain in domains), "")


def _plain(text: str) -> str:
    """Letters and digits only, without accents: "Société Générale" is "societegenerale"."""
    text = "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))
    return re.sub(r"[\W_]+", "", text).casefold()


def _name_pattern(company: str) -> re.Pattern[str] | None:
    name = _LEGAL_FORM.sub("", re.sub(r"\s+", " ", company).strip()).strip(" ,.-")
    if len(name) < 2:
        return None
    words = r"\s+".join(re.escape(word) for word in name.split(" "))
    # A very short name is a word of its own only in its own capitals.
    return re.compile(rf"(?<!\w){words}(?!\w)", 0 if len(name) <= 3 else re.I)


@dataclass(frozen=True)
class Tracked:
    """One open application, as the mail filter sees it."""

    id: int
    company: str
    title: str
    sent_at: datetime
    domains: frozenset[str]  # registered domains of the hosts the form was on
    systems: frozenset[str]  # known application systems that the form went through
    boards: frozenset[str]  # job boards that the form was on

    def names(self, *texts: str) -> bool:
        pattern = _name_pattern(self.company)
        return pattern is not None and any(pattern.search(text) for text in texts)

    def owns(self, domain: str) -> bool:
        """Whether a registered domain is the employer's name: "acme-group.com" for Acme.

        The name, with at most a word such as "group" after it, or the first words of a
        longer name. "pineapple.com" is not Apple's and "acme-careers.net" is not Acme's.
        Somebody else can still register such a domain: this is a hint, never a proof.
        """
        company = _plain(_LEGAL_FORM.sub("", self.company.strip()))
        label = _plain(domain.split(".")[0])
        if len(company) < 4 or len(label) < 4 or domain in _MAILBOX_PROVIDERS:
            return False
        if label.startswith(company):
            return label[len(company) :] in _AFTER_A_COMPANY
        return len(label) >= 5 and company.startswith(label)

    def beside(self, domain: str) -> bool:
        """Whether a domain is named after the system of the form, as "example-mail.com"
        is after "example.io": a system often sends from a domain beside its pages.
        Not for a site that is the employer's own: "acme-careers.net" is not beside Acme's."""
        label = _plain(domain.split(".")[0])
        for own in self.domains:
            site = _plain(own.split(".")[0])
            if (
                len(site) >= 5
                and not self.owns(own)
                and label.startswith(site)
                and label[len(site) :] in _AFTER_A_SYSTEM
            ):
                return True
        return False

    def has_title(self, text: str) -> bool:
        title = re.sub(r"\s+", " ", self.title).strip().casefold()
        return len(title) >= 6 and title in re.sub(r"\s+", " ", text).casefold()


def tracked(
    application_id: int, company: str, title: str, sent_at: datetime, hosts: Iterable[str]
) -> Tracked:
    domains = {domain for host in hosts if (domain := _registrable_domain(host or ""))}
    systems = {domain: system for domain in domains if (system := _mail_system(domain))}
    boards = {domain: board for domain in domains - systems.keys() if (board := _board(domain))}
    return Tracked(
        application_id, company, title, sent_at,
        domains=frozenset(domains - systems.keys() - boards.keys() - _NOT_A_SITE),
        systems=frozenset(systems.values()), boards=frozenset(boards.values()),
    )


#: What ties a mail to an application, strongest first, and how sure that is.
#:
#: - ``sender_domain``: sent from a domain the form was on, with the employer's name;
#: - ``application_system``: sent by a known application system or the job board of the form,
#:   with the employer's name;
#: - ``related_domain``: sent from a domain named after the system of the form, with the
#:   employer's name; ``employer_domain``: sent from a domain that is the employer's name. Both
#:   can be registered by somebody else: shown as not proven, never an alert;
#: - ``loose``: a name in the display name or before the "@", which anybody can write, or the
#:   form's site or system without the employer's name. Kept for the owner to attach.
Tie = Literal["sender_domain", "application_system", "related_domain", "employer_domain", "loose"]
_SURE: dict[Tie, float] = {
    "sender_domain": 0.9, "application_system": 0.8, "related_domain": 0.6,
    "employer_domain": 0.6, "loose": 0.0,
}


@dataclass(frozen=True)
class Link:
    """The application that a mail goes to. *method*: a Tie, or ``thread`` for a later mail of
    a conversation that is attached already."""

    application_id: int
    method: str
    confidence: float
    rings: bool = False  # the sender's domain stands for it, and it speaks of the application


@dataclass(frozen=True)
class Kept:
    """A row that may belong to a sent application."""

    row: Row
    category: Category
    confidence: float
    vendor: str | None
    link: Link | None = None

    @property
    def from_address(self) -> str:
        name = self.row.sender_name.replace("<", "").replace(">", "").strip()
        return f"{name} <{self.row.sender_address}>" if name else self.row.sender_address


def _tie(application: Tracked, row: Row, domain: str) -> Tie | None:
    named = application.names(row.sender_name, row.sender_address, row.subject)
    if domain in application.domains:
        return "sender_domain" if named else "loose"
    if system := _mail_system(domain):
        if system in application.systems:
            return "application_system" if named else "loose"
    elif board := _board(domain):
        # A board's other mail says nothing about this job: only with the name.
        if named and board in application.boards:
            return "application_system"
    elif application.owns(domain):
        return "employer_domain"
    elif named and application.beside(domain):
        return "related_domain"
    return "loose" if named else None


def _the_one(fitting: list[Tracked], row: Row, text: str) -> Tracked | None:
    """Of several applications that fit, the one of the employer named, else of the job named.
    None when neither tells: the owner chooses."""
    for narrowed in (
        fitting,
        [a for a in fitting if a.names(row.sender_name, row.sender_address, text)],
        [a for a in fitting if a.has_title(text)],
    ):
        if len(narrowed) == 1:
            return narrowed[0]
    return None


def decide(
    row: Row, applications: list[Tracked], threads: Mapping[str, int] = MappingProxyType({})
) -> Kept | None:
    """Keep a row, or drop it (None). Only a kept row is ever stored or shown.

    A row is kept when both hold, for an application that was sent before the mail came:

    - its sender has to do with the application (*Tie*);
    - it speaks of an application (about_an_application), names the job, or is worded as
      a rejection or an offer. An employer can also be the owner's bank or operator, and
      a form can pass through a page of a third party: their other mail is dropped.

    A job alert is dropped, and so is everything else.
    """
    domain = _registrable_domain(row.sender_address.rsplit("@", 1)[-1])
    ties: dict[Tracked, Tie] = {
        application: tie for application in applications
        if domain and row.received >= application.sent_at - _BEFORE_SENDING
        and (tie := _tie(application, row, domain))
    }
    if not ties or job_advert(row.subject, row.snippet):
        return None
    sender = f"{row.sender_name} <{row.sender_address}>"
    category, confidence, vendor = classify(sender, row.subject, row.snippet)
    if category == "noise":
        return None
    kept = Kept(row, category, confidence, vendor)
    followed = threads.get(row.thread_id)
    if followed is not None and any(application.id == followed for application in ties):
        # A short answer in a conversation needs no word about an application. It proves no
        # sender, so it rings nothing.
        return replace(kept, link=Link(followed, "thread", 0.7))
    text = f"{row.subject} {row.snippet}"
    evidence = about_an_application(sender, row.subject, row.snippet) or any(
        application.has_title(text) for application in ties
    )
    if not evidence and category not in {"rejection", "offer"}:
        return None
    strongest = max(ties.values(), key=lambda tie: _SURE[tie])
    fitting = [application for application, tie in ties.items() if tie == strongest]
    if strongest == "loose" or (application := _the_one(fitting, row, text)) is None:
        return kept
    rings = strongest in _PROVING and evidence and category in ALERT_CATEGORIES
    return replace(kept, link=Link(application.id, strongest, _SURE[strongest], rings))


# ── The applications and the store ────────────────────────────────────────────


def _host(url: str | None) -> str:
    from backend.applier.prepare import host_of

    try:
        return host_of(url or "")
    except ValueError:
        return ""


async def open_applications(db: AsyncSession, now: datetime) -> list[Tracked]:
    """The sent applications that an employer may still answer, with where each form was."""
    sent_at = func.coalesce(Application.applied_at, Application.created_at)
    rows = (await db.execute(
        select(Application.id, Job.company, Job.title, sent_at, Job.url, Job.apply_url)
        .join(JobMatch, JobMatch.id == Application.job_match_id)
        .join(Job, Job.id == JobMatch.job_id)
        .where(Application.status.in_(OPEN_STATUSES),
               sent_at >= now - timedelta(days=settings.MAILBOX_LOOKBACK_DAYS))
    )).all()
    hosts: defaultdict[int, set[str]] = defaultdict(set)
    for form in await db.scalars(
        select(PrepareRequest).where(PrepareRequest.application_id.in_([row[0] for row in rows]))
    ):
        reached = form.reached_hosts or []
        hosts[form.application_id or 0].update((form.host or "", _host(form.apply_url), *reached))
    return [
        # Without a form of JobPilot's own: where the posting says to apply.
        tracked(number, company or "", title or "", sent,
                hosts.get(number) or {_host(apply_url) or _host(url)})
        for number, company, title, sent, url, apply_url in rows
    ]


async def followed_threads(db: AsyncSession, applications: list[Tracked]) -> dict[str, int]:
    """The conversations that are on an open application already, and on which one.
    A link that the owner confirmed wins over one that JobPilot made."""
    rows = await db.execute(
        select(ApplicationCorrespondence.gmail_thread_id, ApplicationCorrespondence.application_id)
        .where(
            ApplicationCorrespondence.application_id.in_([a.id for a in applications]),
            ApplicationCorrespondence.gmail_thread_id.is_not(None),
        )
        .order_by(ApplicationCorrespondence.confirmed_by_user, ApplicationCorrespondence.created_at)
    )
    return {thread: application_id for thread, application_id in rows if thread}


async def store(kept: Kept, account_email: str) -> GmailMessageReceived | None:
    """Save one kept row, and its link when it has an application. None when it was stored
    before; otherwise what the open pages are told."""
    row, link = kept.row, kept.link
    async with AsyncSessionLocal() as db:
        message = await store_mail(
            db,
            gmail_message_id=row.message_id,
            gmail_thread_id=row.thread_id,
            account_email=account_email,
            from_address=kept.from_address,
            from_domain=row.sender_address.rsplit("@", 1)[-1],
            subject=row.subject or None,
            snippet=row.snippet or None,
            received_at=row.received,
            category=kept.category,
            category_confidence=kept.confidence,
            ats_vendor=kept.vendor,
        )
        if message is None:
            return None
        application = await db.get(Application, link.application_id) if link else None
        if link and application:
            db.add(ApplicationCorrespondence(
                application_id=application.id, message_id=message.id,
                gmail_thread_id=row.thread_id, direction="inbound",
                link_confidence=link.confidence, link_method=link.method,
            ))
            application.last_correspondence_at = max(
                application.last_correspondence_at or row.received, row.received
            )
            # The category only: the words of the mail stay in the mail tables.
            what = _LABEL.get(kept.category)
            db.add(ApplicationEvent(
                application_id=application.id, event_type="mail",
                details=f"The employer's mail looks like {what}" if what
                else "A mail about this application arrived",
            ))
        await db.commit()
        return GmailMessageReceived(
            gmail_message_id=row.message_id,
            from_address=kept.from_address,
            subject=row.subject or None,
            category=kept.category,
            category_confidence=kept.confidence,
            linked_application_id=application.id if application else None,
            link_confidence=link.confidence if link and application else None,
        )


# ── When a read may run ───────────────────────────────────────────────────────
# Whether the Chrome is free for a read (``busy``, ``handed_over``) is decided in
# ``backend/browser/quiet.py``, for this reader and for the posting reader alike.

#: What one look did. All but "read" and "not_readable" sent nothing to Gmail.
Look = Literal["off", "wait", "busy", "api", "nothing", "chrome", "not_readable", "read"]


def _gap() -> timedelta:
    return timedelta(minutes=max(5, settings.MAILBOX_POLL_INTERVAL_MINUTES))


def _try_soon(now: datetime) -> None:
    """After a read that did not happen for a reason that passes: due in a few minutes."""
    choices.remember_mailbox_tracking(
        last_attempt=now - _gap() + timedelta(minutes=_RETRY_MINUTES))


def due(last_attempt: datetime | None, now: datetime) -> bool:
    """One attempt per interval, whether it worked or not: a signed-out mailbox is not
    asked again before the next one. A time in the future is a clock that was wrong."""
    return last_attempt is None or not (last_attempt <= now < last_attempt + _gap())


async def api_connected(db: AsyncSession) -> bool:
    connected = select(GmailCredential.id).where(GmailCredential.enabled.is_(True)).limit(1)
    return await db.scalar(connected) is not None


class _Stopped(Exception):
    """The read was ended before it was complete."""

    def __init__(self, why: Literal["busy", "off"]) -> None:
        self.why: Literal["busy", "off"] = why


async def mailbox_tick() -> None:
    """Read the mailbox if a read is due. Failures never escape into the scheduler."""
    from backend.main import app

    try:
        await tick(app)
    except Exception as exc:  # noqa: BLE001 - the text could hold the owner's data
        logger.warning("Mailbox tracking: tick could not finish: %s", type(exc).__name__)


def _stop(app: FastAPI) -> _Stopped | None:
    if busy(app):
        return _Stopped("busy")
    return None if choices.mailbox_tracking().on else _Stopped("off")


@dataclass(frozen=True)
class _Search:
    """What a read looks for: answers to these applications."""

    email: str
    applications: list[Tracked]
    threads: dict[str, int]
    #: Mail from before the last read is no news. The first read tells what was there already.
    news_since: datetime | None


async def _wanted(app: FastAPI, now: datetime) -> Look | _Search:
    state = choices.mailbox_tracking()
    if not state.on:
        return "off"
    if not due(state.last_attempt, now):
        return "wait"
    if busy(app):
        return "busy"  # Asked again at the next look: no attempt was made.
    async with AsyncSessionLocal() as db:
        if await api_connected(db):
            return "api"
        if await handed_over(db, now):
            return "busy"
        applications = await open_applications(db, now)
        if not applications:
            return "nothing"  # No open application: no search, no tab.
        email = await db.scalar(select(UserProfile.email).where(UserProfile.id == 1))
        return _Search(email or "", applications, await followed_threads(db, applications),
                       state.last_read and state.last_read - timedelta(hours=1))


async def tick(
    app: FastAPI, *, now: datetime | None = None,
    open_chrome: Callable[[], AbstractAsyncContextManager[BrowserContext | None]] = _chrome,
) -> Look:
    now = now or naive_utc_now()
    search = await _wanted(app, now)
    if not isinstance(search, _Search):
        return search
    async with open_chrome() as context:
        if context is None:  # Not running, or it would not let JobPilot in.
            _try_soon(now)
            return "chrome"
        if busy(app):
            return "busy"
        choices.remember_mailbox_tracking(last_attempt=now)
        reading = read_list(
            context, email=search.email,
            since=(min(a.sent_at for a in search.applications) - timedelta(days=1)).date(),
            keep=lambda row: decide(row, search.applications, search.threads),
            fresh_after=search.news_since,
        )
        try:
            # Its tab is closed before anybody else goes on.
            read = await until_stopped(
                reading, lambda: _stop(app), poll_s=_BUSY_POLL_S, expected=(NotReadable,))
        except _Stopped as stopped:
            if stopped.why == "busy":  # The form goes first.
                _try_soon(now)
            return stopped.why
        except NotReadable as exc:
            choices.remember_mailbox_tracking(problem=NOT_READABLE)
            logger.warning("Mailbox tracking: %s (%s)", NOT_READABLE, exc.reason)
            return "not_readable"
    if not choices.mailbox_tracking().on:
        return "off"  # Switched off during the read: nothing of it is kept.
    await _keep(read, search, now)
    return "read"


async def _keep(read: ListRead[Kept], search: _Search, now: datetime) -> None:
    stored, failed = await _store_all(
        read.kept, read.mailbox or search.email, search.news_since)
    # After a row that failed, the next read looks at the same mail again. The addresses were
    # compared in memory; None: Gmail did not name the mailbox.
    choices.remember_mailbox_tracking(
        problem="", other_mailbox=read.same_mailbox is False,
        **({} if failed else {"last_read": now}),
    )
    logger.info(  # Counts only: no sender, no subject.
        "Mailbox tracking: %d rows read on %d page(s), %d kept, %d new, %d failed%s",
        read.rows, read.pages, len(read.kept), stored, failed,
        "" if read.complete else "; older mail of the search was not read",
    )


async def _store_all(
    rows: list[Kept], account: str, news_since: datetime | None
) -> tuple[int, int]:
    """How many rows are new, and how many could not be stored. One alert for the whole read,
    also when a later row fails."""
    stored = failed = 0
    alert = False
    try:
        for kept in rows:
            try:
                saved = await store(kept, account)
            except Exception as exc:  # noqa: BLE001 - one row must not lose the others
                failed += 1
                logger.warning("Mailbox tracking: a row was not stored: %s", type(exc).__name__)
                continue
            if saved is None:
                continue
            stored += 1
            news = news_since is not None and kept.row.unread and kept.row.received >= news_since
            alert |= news and saved.linked_application_id is not None and (
                kept.link is not None and kept.link.rings)
            await manager.broadcast(saved)
    finally:
        if alert:
            try:
                await notify_text("JobPilot", ALERT_TEXT)
            except Exception as exc:  # noqa: BLE001 - a lost alert must not undo the read
                logger.warning("Mailbox alert failed: %s", type(exc).__name__)
    return stored, failed


class Status(BaseModel):
    """For the Settings card."""

    on: bool
    idle: bool  # the Gmail connection is used instead
    problem: str | None
    note: str | None
    last_read_at: datetime | None
    interval_minutes: int
    reads: str


async def status(db: AsyncSession) -> Status:
    state, minutes = choices.mailbox_tracking(), int(_gap().total_seconds() // 60)
    return Status(
        on=state.on, idle=await api_connected(db), problem=state.problem or None,
        note=OTHER_MAILBOX if state.other_mailbox else None, last_read_at=state.last_read,
        interval_minutes=minutes, reads=READS.format(minutes=minutes, handed=HANDED_OVER_MINUTES),
    )
