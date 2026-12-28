"""Employers' replies, read from the mail list of the JobPilot Chrome.

A second source of mail rows beside the Gmail connection (sync.py), for an owner who has
not connected it. chrome_list.py reads the list; this module says which rows may belong to
an application that was sent, stores those like the connection does, attaches a row to
its application when the sender proves it, and sends the "employer answered" alert.

Off until the owner switches it on. Idle while the Gmail connection exists.
"""

from __future__ import annotations

import asyncio
import logging
import re
import unicodedata
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from backend.applier import handover
from backend.applier.harness.mailbox import _registrable_domain, _system
from backend.applier.site_policy import _GENUINE
from backend.browser import choices, chrome
from backend.config import settings
from backend.database import AsyncSessionLocal
from backend.gmail.chrome_list import NotReadable, Row, read_list
from backend.gmail.classifier_heuristics import about_an_application, classify, job_advert
from backend.gmail.sync import ALERT_TEXT, _is_gmail_dedup_violation
from backend.models.application import Application, ApplicationEvent
from backend.models.assist import PrepareRequest
from backend.models.gmail import ApplicationCorrespondence, GmailCredential, GmailMessage
from backend.models.job import Job, JobMatch
from backend.models.user import UserProfile
from backend.monitor.notify import notify_text
from backend.utils.time import naive_utc_now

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
# A form left to the owner keeps the Chrome theirs for this long; the tab can stay open for
# days after it, and the reader's tab opens behind theirs.
HANDED_OVER_MINUTES = 15
# After a read that a form interrupted, or a Chrome that could not be reached.
_RETRY_MINUTES = 5
_BUSY_POLL_S = 0.5
# Domains that send the mail of an application system and serve none of its pages.
_MAIL_ONLY = {"greenhouse-mail.io": "greenhouse", "workablemail.com": "workable"}
# Anybody has an address there: the domain says nothing about an employer.
_MAILBOX_PROVIDERS = frozenset(
    {
        "gmail.com",
        "googlemail.com",
        "outlook.com",
        "hotmail.com",
        "hotmail.fr",
        "live.com",
        "live.fr",
        "yahoo.com",
        "yahoo.fr",
        "icloud.com",
        "proton.me",
        "protonmail.com",
        "orange.fr",
        "wanadoo.fr",
        "free.fr",
        "sfr.fr",
        "laposte.net",
        "gmx.com",
        "gmx.de",
        "gmx.fr",
        "web.de",
        "aol.com",
        "msn.com",
        "me.com",
        "mail.com",
    }
)
# A form can pass through a sign-in page of these: their other mail is not the employer's.
_NOT_A_SITE = _MAILBOX_PROVIDERS | {
    "google.com",
    "microsoft.com",
    "microsoftonline.com",
    "apple.com",
    "facebook.com",
    "github.com",
    "okta.com",
    "auth0.com",
    "franceconnect.gouv.fr",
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


def tracked(application_id: int, company: str, title: str, sent_at: datetime, hosts) -> Tracked:
    domains, systems, boards = set(), set(), set()
    for host in hosts:
        domain = _registrable_domain(host or "")
        if not domain:
            continue
        if system := _mail_system(domain):
            systems.add(system)
        elif board := _board(domain):
            boards.add(board)
        elif domain not in _NOT_A_SITE:
            domains.add(domain)
    return Tracked(
        application_id,
        company,
        title,
        sent_at,
        frozenset(domains),
        frozenset(systems),
        frozenset(boards),
    )


@dataclass(frozen=True)
class Kept:
    """A row that may belong to a sent application, and the application it goes to."""

    row: Row
    category: str
    confidence: float
    vendor: str | None
    application_id: int | None = None
    method: str = ""
    link_confidence: float = 0.0
    rings: bool = False  # the sender's domain stands for it, and it speaks of the application

    @property
    def from_address(self) -> str:
        name = self.row.sender_name.replace("<", "").replace(">", "").strip()
        return f"{name} <{self.row.sender_address}>" if name else self.row.sender_address


def decide(
    row: Row, applications: list[Tracked], threads: dict[str, int] | None = None
) -> Kept | None:
    """Keep a row, or drop it (None). Only a kept row is ever stored or shown.

    A row is kept when both hold, for an application that was sent before the mail came:

    - its sender has to do with the application: the domain is one the form was on, or an
      application system or job board the form went through, or the row names the
      employer in the sender or the subject, or the domain is the employer's name;
    - it speaks of an application (about_an_application), names the job, or is worded as
      a rejection or an offer. An employer can also be the owner's bank or operator, and
      a form can pass through a page of a third party: their other mail is dropped.

    A job alert is dropped, and so is everything else.

    Attached to the application:

    - ``sender_domain``: sent from a domain the form was on, with the employer's name;
    - ``application_system``: sent by a known application system or the job board of the
      form, with the employer's name;
    - ``related_domain``: sent from a domain named after the system of the form, with
      the employer's name; ``employer_domain``: sent from a domain that is the employer's
      name. Both can be registered by somebody else: shown as not proven, never an alert;
    - ``thread``: a later mail of a conversation that is attached already (*threads*).

    A name in the display name or before the "@" can be written by anybody: a row that
    has only that is kept without an application, for the owner to attach. So is mail
    from the form's site or system that does not name the employer.
    """
    domain = _registrable_domain(row.sender_address.rsplit("@", 1)[-1])
    if not domain:
        return None
    system, board = _mail_system(domain), _board(domain)
    text = f"{row.subject} {row.snippet}"
    # Lists of applications by what the sender's domain is to each, strongest first.
    site: list[Tracked] = []
    shared: list[Tracked] = []
    related: list[Tracked] = []
    employer: list[Tracked] = []
    loose: list[Tracked] = []  # kept at most, never attached by itself
    for application in applications:
        if row.received < application.sent_at - _BEFORE_SENDING:
            continue
        named = application.names(row.sender_name, row.sender_address, row.subject)
        if domain in application.domains:
            (site if named else loose).append(application)
        elif system:
            if system in application.systems:
                (shared if named else loose).append(application)
            elif named:
                loose.append(application)
        elif board:
            # A board's other mail says nothing about this job: only with the name.
            if named:
                (shared if board in application.boards else loose).append(application)
        elif application.owns(domain):
            employer.append(application)
        elif named:
            (related if application.beside(domain) else loose).append(application)
    candidates = site + shared + related + employer + loose
    if not candidates:
        return None
    from_address = f"{row.sender_name} <{row.sender_address}>"
    if job_advert(row.subject, row.snippet):
        return None
    category, confidence, vendor = classify(from_address, row.subject, row.snippet)
    if category == "noise":
        return None
    followed = (threads or {}).get(row.thread_id)
    if followed is not None and any(a.id == followed for a in candidates):
        # A conversation that is on the application already: a short answer in it needs
        # no word about an application. It proves no sender, so it rings nothing.
        return Kept(row, category, confidence, vendor, followed, "thread", 0.7)
    evidence = about_an_application(from_address, row.subject, row.snippet) or any(
        a.has_title(text) for a in candidates
    )
    if not evidence and category not in {"rejection", "offer"}:
        return None
    for proven, method, link_confidence in (
        (site, "sender_domain", 0.9),
        (shared, "application_system", 0.8),
        (related, "related_domain", 0.6),
        (employer, "employer_domain", 0.6),
    ):
        if len(proven) > 1:  # Several applications fit: the employer's name, then the job.
            for narrower in (
                [a for a in proven if a.names(row.sender_name, row.sender_address, text)],
                [a for a in proven if a.has_title(text)],
            ):
                if len(narrower) == 1:
                    proven = narrower
                    break
        if len(proven) == 1:
            return Kept(
                row,
                category,
                confidence,
                vendor,
                application_id=proven[0].id,
                method=method,
                link_confidence=link_confidence,
                rings=method in _PROVING and evidence and category in ALERT_CATEGORIES,
            )
        if proven:
            break  # It fits several applications and none better: the owner chooses.
    return Kept(row, category, confidence, vendor)


# ── The applications and the store ────────────────────────────────────────────


def _host(url: str | None) -> str:
    from backend.applier.prepare import host_of

    try:
        return host_of(url or "")
    except ValueError:
        return ""


async def open_applications(db, now: datetime) -> list[Tracked]:
    """The sent applications that an employer may still answer, with where each form was."""
    oldest = now - timedelta(days=settings.MAILBOX_LOOKBACK_DAYS)
    rows = (
        await db.execute(
            select(Application, Job.company, Job.title, Job.url, Job.apply_url)
            .join(JobMatch, JobMatch.id == Application.job_match_id)
            .join(Job, Job.id == JobMatch.job_id)
            .where(Application.status.in_(OPEN_STATUSES))
        )
    ).all()
    rows = [row for row in rows if (row[0].applied_at or row[0].created_at) >= oldest]
    hosts: dict[int, set[str]] = {}
    forms = await db.execute(
        select(
            PrepareRequest.application_id,
            PrepareRequest.host,
            PrepareRequest.apply_url,
            PrepareRequest.reached_hosts,
        ).where(PrepareRequest.application_id.in_([row[0].id for row in rows]))
    )
    for application_id, host, apply_url, reached in forms:
        found = hosts.setdefault(application_id, set())
        found.update((host or "", _host(apply_url)))
        found.update(item for item in reached or () if isinstance(item, str))
    return [
        tracked(
            application.id,
            company or "",
            title or "",
            application.applied_at or application.created_at,
            # Without a form of JobPilot's own: where the posting says to apply.
            hosts.get(application.id) or {_host(apply_url) or _host(url)},
        )
        for application, company, title, url, apply_url in rows
    ]


async def followed_threads(db, applications: list[Tracked]) -> dict[str, int]:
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


@dataclass(frozen=True)
class Stored:
    message: GmailMessage
    application_id: int | None = None  # the application it was attached to
    method: str = ""


async def store(kept: Kept, account_email: str) -> Stored | None:
    """Save one kept row, and its link when it has an application. None when it was stored."""
    async with AsyncSessionLocal() as db:
        if await db.scalar(
            select(GmailMessage.id).where(GmailMessage.gmail_message_id == kept.row.message_id)
        ):
            return None
        message = GmailMessage(
            gmail_message_id=kept.row.message_id,
            gmail_thread_id=kept.row.thread_id,
            account_email=account_email,
            from_address=kept.from_address,
            from_domain=kept.row.sender_address.rsplit("@", 1)[-1],
            subject=kept.row.subject or None,
            snippet=kept.row.snippet or None,
            received_at=kept.row.received,
            category=kept.category,
            category_confidence=kept.confidence,
            classified_by="heuristic",
            ats_vendor=kept.vendor,
        )
        db.add(message)
        try:
            await db.flush()
        except IntegrityError as exc:
            await db.rollback()
            if _is_gmail_dedup_violation(exc):
                return None
            raise
        application_id, method, confidence = (
            kept.application_id,
            kept.method,
            kept.link_confidence,
        )
        application = await db.get(Application, application_id) if application_id else None
        if application is not None:
            db.add(
                ApplicationCorrespondence(
                    application_id=application.id,
                    message_id=message.id,
                    gmail_thread_id=message.gmail_thread_id,
                    direction="inbound",
                    link_confidence=confidence,
                    link_method=method,
                    confirmed_by_user=False,
                )
            )
            application.last_correspondence_at = max(
                application.last_correspondence_at or kept.row.received, kept.row.received
            )
            # The category only: the words of the mail stay in the mail tables.
            db.add(
                ApplicationEvent(
                    application_id=application.id,
                    event_type="mail",
                    details=f"The employer's mail looks like {_LABEL[kept.category]}"
                    if kept.category in _LABEL
                    else "A mail about this application arrived",
                )
            )
        await db.commit()
        await db.refresh(message)
        db.expunge(message)
        if application is None:
            return Stored(message)
        return Stored(message, application.id, method)


# ── When a read may run ───────────────────────────────────────────────────────


def busy(app) -> bool:
    """Whether a form is being filled, waits for its turn or is in the owner's hands now.

    The engine counts a form from its start to its end, the wait for the owner's sign-in,
    CAPTCHA or press included. A phone link is the owner acting in a tab.
    """
    engine = getattr(app.state, "apply_engine", None)
    return bool(engine is not None and engine.busy) or handover.any_live()


async def handed_over(db, now: datetime) -> bool:
    """Whether a form was left to the owner a moment ago: they are likely in that tab."""
    from backend.applier.prepare import WAITING

    since = now - timedelta(minutes=HANDED_OVER_MINUTES)
    return (
        await db.scalar(
            select(PrepareRequest.id)
            .where(PrepareRequest.status.in_(WAITING), PrepareRequest.finished_at >= since)
            .limit(1)
        )
    ) is not None


def _time(value) -> datetime | None:
    try:
        found = datetime.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        return None
    if found is not None and found.tzinfo is not None:
        found = found.astimezone(UTC).replace(tzinfo=None)
    return found


def _gap() -> timedelta:
    return timedelta(minutes=max(5, settings.MAILBOX_POLL_INTERVAL_MINUTES))


def _soon(now: datetime) -> str:
    """The time of an attempt that makes the next one due in a few minutes: for a read
    that did not happen for a reason that passes."""
    return (now - _gap() + timedelta(minutes=_RETRY_MINUTES)).isoformat()


def due(state: dict, now: datetime) -> bool:
    """One attempt per interval, whether it worked or not: a signed-out mailbox is not
    asked again before the next one."""
    last = _time(state.get("last_attempt"))
    return last is None or not (last <= now < last + _gap())


async def api_connected(db) -> bool:
    return (
        await db.scalar(
            select(GmailCredential.id).where(GmailCredential.enabled.is_(True)).limit(1)
        )
    ) is not None


@asynccontextmanager
async def _chrome():
    """The running JobPilot Chrome, or None. It is never started for this."""
    endpoint = await asyncio.to_thread(chrome.running_endpoint)
    if endpoint is None:
        yield None
        return
    from playwright.async_api import async_playwright  # noqa: PLC0415 - heavy, rarely needed

    async with async_playwright() as playwright:
        try:
            browser = await chrome.attach(playwright, f"http://127.0.0.1:{endpoint['port']}")
        except chrome.AttachBlocked:
            yield None
            return
        yield browser.contexts[0] if browser.contexts else None


class _FormStarted(Exception):
    pass


class _SwitchedOff(Exception):
    pass


def _on() -> bool:
    return choices.mailbox_tracking().get("on") is True


async def _read_unless_busy(app, context, **arguments):
    """Read the list, and give the Chrome back at once when a form starts meanwhile."""
    read = asyncio.create_task(read_list(context, **arguments))
    try:
        while True:
            done, _ = await asyncio.wait({read}, timeout=_BUSY_POLL_S)
            if done:
                return read.result()
            if busy(app):
                raise _FormStarted
            if not _on():
                raise _SwitchedOff  # The owner's word holds at once.
    finally:
        if not read.done():
            read.cancel()
            with suppress(asyncio.CancelledError, NotReadable):
                await read  # Its tab is closed before anybody else goes on.


async def mailbox_tick() -> None:
    """Read the mailbox if a read is due. Failures never escape into the scheduler."""
    from backend.main import app

    try:
        await tick(app)
    except Exception as exc:  # noqa: BLE001 - the text could hold the owner's data
        logger.warning("Mailbox tracking: tick could not finish: %s", type(exc).__name__)


async def tick(app, *, now: datetime | None = None, open_chrome=_chrome) -> str:
    """One look. The answer says what happened, for the tests and the log."""
    state = choices.mailbox_tracking()
    now = now or naive_utc_now()
    if state.get("on") is not True:
        return "off"
    if not due(state, now):
        return "wait"
    if busy(app):
        return "busy"  # Asked again at the next look: no attempt was made.
    async with AsyncSessionLocal() as db:
        if await api_connected(db):
            return "api"
        if await handed_over(db, now):
            return "busy"
        applications = await open_applications(db, now)
        threads = await followed_threads(db, applications) if applications else {}
        profile = await db.get(UserProfile, 1)
    if not applications:
        return "nothing"  # No open application: no search, no tab.
    email = (profile.email if profile else "") or ""
    last_read = _time(state.get("last_read"))
    since = (min(a.sent_at for a in applications) - timedelta(days=1)).date()
    async with open_chrome() as context:
        if context is None:
            # Not running, or it would not let JobPilot in: asked again in a few minutes.
            choices.remember_mailbox_tracking(last_attempt=_soon(now))
            return "chrome"
        if busy(app):
            return "busy"
        choices.remember_mailbox_tracking(last_attempt=now.isoformat())
        try:
            read = await _read_unless_busy(
                app,
                context,
                email=email,
                since=since,
                keep=lambda row: decide(row, applications, threads),
                fresh_after=last_read - timedelta(hours=1) if last_read else None,
            )
        except _FormStarted:
            # The form goes first, and the read is tried again soon after it.
            choices.remember_mailbox_tracking(last_attempt=_soon(now))
            return "busy"
        except _SwitchedOff:
            return "off"
        except NotReadable as exc:
            choices.remember_mailbox_tracking(problem=NOT_READABLE)
            logger.warning("Mailbox tracking: %s (%s)", NOT_READABLE, exc.reason)
            return "not_readable"
    if not _on():
        return "off"  # Switched off during the read: nothing of it is kept.
    stored = alert = failed = 0
    try:
        for kept in read.kept:
            try:
                saved = await store(kept, read.mailbox or email)
            except Exception as exc:  # noqa: BLE001 - one row must not lose the others
                failed += 1
                logger.warning("Mailbox tracking: a row was not stored: %s", type(exc).__name__)
                continue
            if saved is None:
                continue
            stored += 1
            # The first read tells what was there already, and a mail the owner has read
            # needs no alert.
            if (
                kept.rings
                and saved.application_id is not None
                and kept.row.unread
                and last_read is not None
                and kept.row.received >= last_read - timedelta(hours=1)
            ):
                alert += 1
            await _announce(saved, kept.link_confidence)
    finally:
        if alert:  # One for the whole read, also when a later row failed.
            try:
                await notify_text("JobPilot", ALERT_TEXT)
            except Exception as exc:  # noqa: BLE001 - a lost alert must not undo the read
                logger.warning("Mailbox alert failed: %s", type(exc).__name__)
    # Compared in memory; only the answer is kept. None: Gmail did not name the mailbox.
    # After a row that failed, the next read looks at the same mail again.
    choices.remember_mailbox_tracking(
        problem="",
        other_mailbox=read.same_mailbox is False,
        **({} if failed else {"last_read": now.isoformat()}),
    )
    # Counts only: no sender, no subject.
    logger.info(
        "Mailbox tracking: %d rows read on %d page(s), %d kept, %d new, %d failed%s",
        read.rows,
        read.pages,
        len(read.kept),
        stored,
        failed,
        "" if read.complete else "; older mail of the search was not read",
    )
    return "read"


async def _announce(saved: Stored, confidence: float) -> None:
    message, application_id = saved.message, saved.application_id
    try:
        from backend.api.ws import broadcast_gmail_message_received

        await broadcast_gmail_message_received(
            gmail_message_id=message.gmail_message_id,
            from_address=message.from_address,
            subject=message.subject,
            category=message.category,
            category_confidence=message.category_confidence,
            linked_application_id=application_id,
            link_confidence=confidence if application_id is not None else None,
        )
    except Exception as exc:  # noqa: BLE001 - the open pages are told at their next load
        logger.debug("Mailbox tracking: no page was told: %s", type(exc).__name__)


async def status(db) -> dict:
    """For the Settings card."""
    state = choices.mailbox_tracking()
    minutes = max(5, settings.MAILBOX_POLL_INTERVAL_MINUTES)
    return {
        "on": state.get("on") is True,
        "idle": await api_connected(db),  # The Gmail connection is used instead.
        "problem": state.get("problem") or None,
        "note": OTHER_MAILBOX if state.get("other_mailbox") is True else None,
        "last_read_at": state.get("last_read") or None,
        "interval_minutes": minutes,
        "reads": READS.format(minutes=minutes, handed=HANDED_OVER_MINUTES),
    }
