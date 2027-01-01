"""Replies read in the JobPilot Chrome: which rows are kept, what is stored, when it runs.

No browser here: the list reader is replaced by rows. The reader itself is in
tests/test_gmail_chrome_list.py.
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from backend.applier import handover
from backend.browser import choices
from backend.database import AsyncSessionLocal
from backend.gmail import mailbox_tracking as tracking
from backend.gmail.chrome_list import ListRead, NotReadable, Row
from backend.gmail.sync import ALERT_TEXT
from backend.models.application import Application, ApplicationEvent
from backend.models.assist import PrepareRequest
from backend.models.gmail import ApplicationCorrespondence, GmailMessage
from backend.models.user import UserProfile
from tests.factories import (
    make_application,
    make_correspondence,
    make_gmail_credential,
    make_gmail_message,
    make_job,
    make_job_match,
)

NOW = datetime(2026, 12, 28, 12)
SENT = NOW - timedelta(days=2)
PRIVATE = ("Camille Martin", "camille@famille-martin.fr", "Dîner samedi ?", "On réserve où ?")


def _logged(caplog) -> str:
    """What JobPilot's own code logged (the database driver logs its statements in tests)."""
    return "\n".join(r.getMessage() for r in caplog.records if r.name.startswith("backend"))


def row(
    name="Acme Recruiting",
    address="jobs@acme.com",
    subject="Your application",
    snippet="We received your application.",
    at=NOW - timedelta(minutes=10),
    unread=True,
    n=1,
) -> Row:
    return Row(
        message_id=f"18c2f123abc4{n:04x}",
        thread_id=f"18c2f123abc4{n:04x}",
        sender_name=name,
        sender_address=address,
        subject=subject,
        snippet=snippet,
        received=at,
        unread=unread,
    )


def acme(hosts=("careers.acme.com",), id=1, company="Acme", title="Robotics Engineer", sent=SENT):
    return tracking.tracked(id, company, title, sent, hosts)


# ── Which rows are kept, and which are attached ───────────────────────────────


def test_mail_from_the_site_of_the_form_is_kept_and_attached():
    kept = tracking.decide(row(), [acme()])
    assert kept and (kept.application_id, kept.method, kept.category) == (
        1,
        "sender_domain",
        "ats_ack",
    )


@pytest.mark.parametrize(
    "fields",
    [
        dict(zip(("name", "address", "subject", "snippet"), PRIVATE)),
        # A name alone: the employer is also the owner's operator, bank or shop.
        {
            "name": "Acme",
            "address": "billing@acme-pay.net",
            "subject": "Acme: your invoice",
            "snippet": "Your invoice of December is ready.",
        },
        {
            "name": "Acme Shop",
            "address": "news@shop-deals.net",
            "subject": "Acme deals of the week",
            "snippet": "Up to 30 % off.",
        },
        # The job board of the form, about something else.
        {
            "name": "LinkedIn",
            "address": "messages-noreply@linkedin.com",
            "subject": "Camille sent you a message",
            "snippet": "Salut, tu fais quoi samedi ?",
        },
        # Job alerts, also from the site itself and when they name the employer.
        {"address": "alerts@acme.com", "subject": "New jobs for you at Acme", "snippet": "5 jobs"},
        {
            "name": "LinkedIn Job Alerts",
            "address": "jobalerts-noreply@linkedin.com",
            "subject": "Acme is hiring: new jobs for you",
            "snippet": "Robotics Engineer",
        },
        # An application system that this application did not use, without the employer's name.
        {
            "name": "Recruiting",
            "address": "no-reply@greenhouse.io",
            "subject": "Your application",
            "snippet": "Thank you for applying to Other Company.",
        },
        {"address": "broken"},
    ],
)
def test_other_rows_are_dropped(fields):
    hosts = ("careers.acme.com", "www.linkedin.com")
    assert tracking.decide(row(**fields), [acme(hosts)]) is None


def test_mail_from_before_the_application_is_dropped():
    assert tracking.decide(row(at=SENT - timedelta(hours=2)), [acme()]) is None
    assert tracking.decide(row(at=SENT - timedelta(minutes=5)), [acme()]) is not None


@pytest.mark.parametrize(
    ("name", "address"),
    [
        ("Acme Recruiting", "hr@talent-mail.net"),  # the name is in the display name only
        ("Acme", "acme@recruit-mail.net"),  # and before the "@"
        ("Acme HR", "jobs@acme.com.recruit-mail.net"),  # and in a sub-domain of somebody else
        ("Acme Recruiting", "acme@lever.co"),  # a system this application did not use
        ("Acme Recruiting", "candidats@gmail.com"),
    ],
)
def test_a_look_alike_sender_is_kept_but_never_attached(name, address):
    kept = tracking.decide(
        row(
            name=name,
            address=address,
            subject="Interview invitation for Robotics Engineer",
            snippet="We would like to invite you to an interview.",
        ),
        [acme()],
    )
    assert kept is not None and kept.category == "interview_invite"
    assert kept.application_id is None and kept.method == ""


def test_an_application_system_needs_the_employers_name_to_attach():
    used = acme(("acme.teamtailor.com", "www.linkedin.com"))
    named = tracking.decide(row(name="Acme", address="no-reply@teamtailor.com"), [used])
    assert named and (named.application_id, named.method) == (1, "application_system")
    unnamed = tracking.decide(
        row(name="Recruiting", address="no-reply@teamtailor.com", subject="Your application"),
        [used],
    )
    assert unnamed is not None and unnamed.application_id is None
    board = tracking.decide(
        row(
            name="LinkedIn",
            address="jobs-noreply@linkedin.com",
            subject="Your application was sent to Acme",
        ),
        [used],
    )
    assert board and (board.application_id, board.method) == (1, "application_system")
    assert (
        tracking.decide(
            row(
                name="Acme",
                address="x@linkedin.attacker-site.net",
                subject="Acme interview",
                snippet="Interview invitation",
            ),
            [used],
        ).application_id
        is None
    )


def test_the_mail_domain_of_a_system_counts_as_that_system():
    used = acme(("boards.greenhouse.io",))
    kept = tracking.decide(row(name="Acme", address="no-reply@greenhouse-mail.io"), [used])
    assert kept and kept.method == "application_system"


def test_a_form_on_a_system_that_jobpilot_does_not_know():
    """A recruiting site reached from a job board, as "careers.example-ats.io"."""
    used = acme(("www.linkedin.com", "careers.example-ats.io"), company="Acme Robotics")
    site = tracking.decide(row(name="Acme Robotics", address="no-reply@example-ats.io"), [used])
    assert site and site.method == "sender_domain"
    beside = tracking.decide(
        row(name="Acme Robotics", address="notify@example-ats-mail.com"), [used]
    )
    # A domain named after the system: anybody can register one, so it proves nothing.
    assert beside and (beside.application_id, beside.method) == (1, "related_domain")
    assert not beside.rings
    assert (
        tracking.decide(row(name="Recruiting", address="notify@example-ats-mail.com"), [used])
        is None
    )
    # The employer's own domain, which the form never touched.
    own = tracking.decide(
        row(
            name="Marie Dupont",
            address="marie.dupont@acme-robotics.fr",
            subject="Votre candidature",
            snippet="Nous souhaitons vous rencontrer.",
        ),
        [used],
    )
    assert own and (own.application_id, own.method, own.link_confidence) == (
        1,
        "employer_domain",
        0.6,
    )
    # The same domain, about something else: its name alone is not enough.
    assert (
        tracking.decide(
            row(
                name="Acme Robotics",
                address="billing@acme-robotics.fr",
                subject="Facture 4411",
                snippet="Votre facture est disponible.",
            ),
            [used],
        )
        is None
    )


def test_a_sign_in_page_on_the_way_is_not_the_site_of_the_form():
    used = acme(("accounts.google.com", "careers.acme.com", "login.microsoftonline.com"))
    assert used.domains == {"acme.com"}
    assert (
        tracking.decide(
            row(
                name="Google",
                address="no-reply@google.com",
                subject="Security alert",
                snippet="New sign-in on Linux",
            ),
            [used],
        )
        is None
    )


def test_two_applications_at_one_site_are_told_apart_by_the_job_or_left_to_the_owner():
    both = [acme(id=1, title="Robotics Engineer"), acme(id=2, title="Controls Engineer")]
    titled = tracking.decide(row(subject="Your application: Controls Engineer"), both)
    assert titled and titled.application_id == 2
    unclear = tracking.decide(row(), both)
    assert unclear is not None and unclear.application_id is None


def test_two_employers_on_one_unknown_system_are_told_apart_by_the_name():
    both = [
        acme(("careers.example-ats.io",), id=1, company="Acme"),
        acme(("careers.example-ats.io",), id=2, company="Globex"),
    ]
    kept = tracking.decide(row(name="Globex Talent", address="no-reply@example-ats.io"), both)
    assert kept and kept.application_id == 2


@pytest.mark.parametrize(
    ("company", "address"),
    [
        ("Apple", "jobs@pineapple.com"),  # the name inside another word
        ("Meta", "hello@metamask.io"),
        ("Acme", "jobs@acme-careers.net"),  # what a look-alike is made of
        ("Acme Robotics", "talent@acmerobotics-careers.net"),
        ("Acme", "jobs@acme.co.attacker-site.net"),
    ],
)
def test_a_domain_that_only_resembles_the_employer_is_never_attached(company, address):
    used = acme(("jobs.example-ats.io",), company=company)
    domain = address.rsplit("@", 1)[-1]
    assert not used.owns(tracking._registrable_domain(domain)) and not used.beside(domain)
    invitation = dict(
        subject="Interview invitation for Robotics Engineer",
        snippet="We would like to invite you to an interview.",
    )
    # The name is written where anybody can write it: kept for the owner to judge, attached
    # to nothing, no alert.
    kept = tracking.decide(row(name=company, address=address, **invitation), [used])
    assert kept is not None and kept.application_id is None and not kept.rings
    # The same when only the address carries it; with no name at all, the row is dropped.
    bare = tracking.decide(row(name="Recruiting", address=address, **invitation), [used])
    assert bare is None or (bare.application_id is None and not bare.rings)
    nameless = address.replace(company.split()[0].casefold(), "zz")
    assert tracking.decide(row(name="Recruiting", address=nameless, **invitation), [used]) is None


@pytest.mark.parametrize(
    ("company", "domain", "owned"),
    [
        ("Acme", "acme.com", True),
        ("Acme", "acme-group.com", True),
        ("Acme Robotics SAS", "acme-robotics.fr", True),
        ("Acme Robotics", "acmerobotics.io", True),
        ("Société Générale Assurances", "societegenerale.com", True),
        ("Acme", "acmeous.com", False),
        ("Acme", "acme-jobs.com", False),
        ("Ab", "ab.com", False),  # too short to mean anything
        ("Proton", "proton.me", False),  # a mailbox provider: anybody has an address there
    ],
)
def test_which_domain_is_the_employers_name(company, domain, owned):
    assert acme(company=company).owns(domain) is owned


def test_a_page_of_somebody_else_on_the_way_does_not_speak_for_the_employer():
    """A form can pass through a survey, a calendar or the site of another employer."""
    used = acme(("careers.example-ats.io", "form.survey-tool.net"))
    # Another employer on the same system: kept, since it speaks of an application, but not
    # attached to Acme.
    other = tracking.decide(
        row(name="Globex Talent", address="no-reply@example-ats.io", subject="Your application"),
        [used],
    )
    assert other is not None and other.application_id is None and not other.rings
    # The same senders about anything else, also with the employer's name.
    for fields in (
        {"name": "Survey Tool", "subject": "Your results are ready", "snippet": "See them now."},
        {"name": "Acme", "subject": "Acme: are you available?", "snippet": "Join our webinar."},
        {"name": "Acme", "subject": "Your invoice from Acme", "snippet": "Please take note."},
    ):
        assert tracking.decide(row(address="hello@survey-tool.net", **fields), [used]) is None


def test_a_common_word_as_company_name_attaches_no_private_message():
    used = acme(("www.linkedin.com",), company="Free", title="Network Engineer")
    private = row(
        name="LinkedIn",
        address="messages-noreply@linkedin.com",
        subject="Camille: are you free on Saturday?",
        snippet="Salut, tu fais quoi samedi ?",
    )
    assert tracking.decide(private, [used]) is None
    sent = row(
        name="LinkedIn",
        address="jobs-noreply@linkedin.com",
        subject="Your application was sent to Free",
        snippet="Network Engineer",
    )
    kept = tracking.decide(sent, [used])
    assert kept and (kept.application_id, kept.method) == (1, "application_system")


def test_only_a_sender_of_the_form_itself_can_ring():
    invitation = dict(
        subject="Interview invitation for Robotics Engineer",
        snippet="We would like to invite you to an interview.",
    )
    assert tracking.decide(row(**invitation), [acme()]).rings
    system = tracking.decide(
        row(name="Acme", address="no-reply@teamtailor.com", **invitation),
        [acme(("acme.teamtailor.com",))],
    )
    assert system.method == "application_system" and system.rings
    # The employer's name as a domain that the form never touched: somebody else can own it.
    own = tracking.decide(
        row(name="Marie Dupont", address="marie@acme-group.com", **invitation),
        [acme(("jobs.example-ats.io",))],
    )
    assert (own.application_id, own.method, own.rings) == (1, "employer_domain", False)
    # A confirmation and a rejection are shown, and ring nothing.
    assert not tracking.decide(row(), [acme()]).rings


# ── The store ─────────────────────────────────────────────────────────────────


async def _application(
    company="Acme",
    apply_url="https://careers.acme.com/jobs/1",
    status="applied",
    sent=SENT,
    title="Robotics Engineer",
) -> int:
    async with AsyncSessionLocal() as db:
        job = make_job(company=company, title=title, apply_url=apply_url, unique=True)
        db.add(job)
        await db.flush()
        match = make_job_match(job_id=job.id)
        db.add(match)
        await db.flush()
        application = make_application(
            method="auto", status=status, job_match_id=match.id, applied_at=sent
        )
        db.add(application)
        if await db.get(UserProfile, 1) is None:
            db.add(UserProfile(id=1, full_name="Ada Example", email="ada@gmail.com"))
        await db.commit()
        return application.id


async def _rows(model):
    async with AsyncSessionLocal() as db:
        return (await db.execute(select(model))).scalars().all()


async def test_open_applications_know_where_each_form_was():
    first = await _application()
    await _application(company="Old", sent=NOW - timedelta(days=200))
    await _application(company="Gone", status="rejected")
    await _application(company="Draft", status="pending")
    board = await _application(company="Globex", apply_url="https://www.linkedin.com/jobs/view/1")
    async with AsyncSessionLocal() as db:
        application = await db.get(Application, board)
        db.add(
            PrepareRequest(
                job_match_id=application.job_match_id,
                application_id=board,
                status="closed",
                apply_url="https://www.linkedin.com/jobs/view/1",
                host="linkedin.com",
                reached_hosts=["careers.example-ats.io", "www.linkedin.com"],
            )
        )
        await db.commit()
        found = {a.id: a for a in await tracking.open_applications(db, NOW)}
    assert set(found) == {first, board}
    assert found[first].domains == {"acme.com"} and found[first].sent_at == SENT
    assert found[board].domains == {"example-ats.io"} and found[board].boards == {"linkedin"}


async def test_a_kept_row_is_stored_once_with_its_link_and_an_event():
    application = await _application()
    kept = tracking.decide(
        row(subject="Interview invitation", snippet="Are you available?"), [acme(id=application)]
    )
    saved = await tracking.store(kept, "ada@gmail.com")
    assert saved and (saved.linked_application_id, saved.link_confidence) == (application, 0.9)
    assert await tracking.store(kept, "ada@gmail.com") is None
    (message,) = await _rows(GmailMessage)
    assert (message.from_address, message.from_domain, message.category) == (
        "Acme Recruiting <jobs@acme.com>",
        "acme.com",
        "interview_invite",
    )
    (link,) = await _rows(ApplicationCorrespondence)
    assert (
        link.application_id,
        link.message_id,
        link.link_method,
        link.confirmed_by_user,
        link.direction,
    ) == (application, message.id, "sender_domain", False, "inbound")
    (event,) = await _rows(ApplicationEvent)
    assert event.event_type == "mail" and "interview invitation" in event.details
    # The category only: no word of the mail.
    assert "available" not in event.details and "Acme" not in event.details
    async with AsyncSessionLocal() as db:
        assert (await db.get(Application, application)).last_correspondence_at == kept.row.received


async def test_a_later_mail_of_an_attached_conversation_follows_it():
    application = await _application()
    applications = [acme(id=application)]
    look_alike = dict(
        name="Acme Recruiting",
        address="hr@talent-mail.net",
        subject="Interview invitation",
        snippet="Interview invitation",
    )
    first = tracking.decide(row(**look_alike, n=1), applications)
    assert (await tracking.store(first, "ada@gmail.com")).linked_application_id is None
    async with AsyncSessionLocal() as db:  # The owner attaches it in the Inbox.
        message = (await db.execute(select(GmailMessage))).scalar_one()
        db.add(
            make_correspondence(
                application_id=application,
                message_id=message.id,
                gmail_thread_id=message.gmail_thread_id,
                confirmed_by_user=True,
            )
        )
        await db.commit()
        threads = await tracking.followed_threads(db, applications)
    assert threads == {first.row.thread_id: application}

    def answer(**fields):
        return dataclasses.replace(
            row(**fields, n=9), thread_id=first.row.thread_id, message_id="18c2f123abc40009"
        )

    # A short answer in it says nothing of an application, and needs not.
    short = dict(look_alike, subject="Re: Tuesday", snippet="See you then.")
    assert tracking.decide(answer(**short), applications) is None
    later = tracking.decide(answer(**short), applications, threads)
    assert (later.application_id, later.method, later.rings) == (application, "thread", False)
    saved = await tracking.store(later, "ada@gmail.com")
    assert (saved.linked_application_id, saved.link_confidence) == (application, 0.7)
    # The number of a conversation lets nobody else in.
    assert (
        tracking.decide(
            answer(**dict(zip(("name", "address", "subject", "snippet"), PRIVATE))),
            applications,
            threads,
        )
        is None
    )


# ── When it runs ──────────────────────────────────────────────────────────────


def _app(busy=False):
    return SimpleNamespace(state=SimpleNamespace(apply_engine=SimpleNamespace(busy=busy)))


@asynccontextmanager
async def _chrome():
    yield object()


@pytest.fixture
def alerts(monkeypatch):
    notify = AsyncMock(return_value=True)
    monkeypatch.setattr(tracking, "notify_text", notify)
    return notify


@pytest.fixture
def reads(monkeypatch):
    """Replace the list reader: ``reads.rows`` are what the mailbox shows."""
    state = SimpleNamespace(rows=[], calls=[], error=None, mailbox="", same=None)

    async def read_list(context, *, email, since, keep, fresh_after=None):
        state.calls.append(SimpleNamespace(email=email, since=since, fresh_after=fresh_after))
        if state.error:
            raise state.error
        kept = [item for item in map(keep, state.rows) if item is not None]
        return ListRead(
            kept=kept, rows=len(state.rows), pages=1, mailbox=state.mailbox, same_mailbox=state.same
        )

    monkeypatch.setattr(tracking, "read_list", read_list)
    return state


async def _tick(now=NOW, app=None, chrome=_chrome):
    return await tracking.tick(app or _app(), now=now, open_chrome=chrome)


async def test_it_is_off_until_the_owner_switches_it_on(reads):
    await _application()
    assert await _tick() == "off"
    choices.remember_mailbox_tracking(on=False)
    assert await _tick() == "off"
    assert reads.calls == [] and "last_attempt" not in choices.mailbox_tracking()


async def test_it_stays_idle_while_the_gmail_connection_exists(reads):
    await _application()
    choices.remember_mailbox_tracking(on=True)
    async with AsyncSessionLocal() as db:
        db.add(make_gmail_credential())
        await db.commit()
    assert await _tick() == "api" and reads.calls == []


async def test_it_reads_nothing_without_an_open_application_or_a_running_chrome(reads):
    choices.remember_mailbox_tracking(on=True)
    assert await _tick() == "nothing"
    await _application()

    @asynccontextmanager
    async def no_chrome():
        yield None

    assert await _tick(chrome=no_chrome) == "chrome"
    # The Chrome is looked for again in a few minutes, not at every look.
    assert await _tick(NOW + timedelta(minutes=4), chrome=no_chrome) == "wait"
    assert await _tick(NOW + timedelta(minutes=5)) == "read"
    assert len(reads.calls) == 1


@pytest.mark.parametrize("why", ["form", "phone"])
async def test_it_does_not_run_while_a_form_is_filled_or_in_the_owners_hands(
    reads, monkeypatch, why
):
    await _application()
    choices.remember_mailbox_tracking(on=True)
    if why == "phone":
        monkeypatch.setattr(handover, "_live", {object(): SimpleNamespace(live=True)})
    assert await _tick(app=_app(busy=why == "form")) == "busy"
    # No attempt was made: the next look may read.
    assert reads.calls == [] and "last_attempt" not in choices.mailbox_tracking()
    monkeypatch.setattr(handover, "_live", {object(): SimpleNamespace(live=False)})
    assert await _tick() == "read"


async def test_a_form_that_starts_during_the_read_gets_the_chrome_back(monkeypatch):
    await _application()
    choices.remember_mailbox_tracking(on=True)
    app, closed = _app(), asyncio.Event()

    async def slow_read(context, **arguments):
        try:
            app.state.apply_engine.busy = True  # A form starts while the list loads.
            await asyncio.sleep(60)
        finally:
            closed.set()  # Where the reader closes its tab.

    monkeypatch.setattr(tracking, "read_list", slow_read)
    monkeypatch.setattr(tracking, "_BUSY_POLL_S", 0.05)
    assert await asyncio.wait_for(_tick(app=app), 5) == "busy"
    assert closed.is_set() and await _rows(GmailMessage) == []
    state = choices.mailbox_tracking()
    assert "last_read" not in state
    # The read is tried again soon after the form, not a whole interval later.
    assert not tracking.due(state, NOW + timedelta(minutes=4))
    assert tracking.due(state, NOW + timedelta(minutes=5))


@pytest.mark.parametrize("when", ["during", "at the end"])
async def test_switching_it_off_during_a_read_keeps_nothing_of_it(monkeypatch, alerts, when):
    await _application()
    choices.remember_mailbox_tracking(on=True, last_read=(NOW - timedelta(hours=1)).isoformat())
    closed = asyncio.Event()

    async def read_list(context, *, keep, **arguments):
        choices.remember_mailbox_tracking(on=False)  # The owner uses the switch meanwhile.
        try:
            if when == "during":
                await asyncio.sleep(60)
        finally:
            closed.set()
        invitation = row(subject="Interview invitation", snippet="We invite you to an interview.")
        return ListRead(kept=[keep(invitation)], rows=1, pages=1)

    monkeypatch.setattr(tracking, "read_list", read_list)
    monkeypatch.setattr(tracking, "_BUSY_POLL_S", 0.05)
    assert await asyncio.wait_for(_tick(), 5) == "off"
    assert closed.is_set() and await _rows(GmailMessage) == []
    alerts.assert_not_awaited()
    assert choices.mailbox_tracking()["last_read"] == (NOW - timedelta(hours=1)).isoformat()


@pytest.mark.parametrize(("minutes_ago", "answer"), [(5, "busy"), (20, "read")])
async def test_a_form_just_left_to_the_owner_keeps_the_chrome_theirs(reads, minutes_ago, answer):
    application = await _application()
    choices.remember_mailbox_tracking(on=True)
    async with AsyncSessionLocal() as db:
        db.add(
            PrepareRequest(
                job_match_id=(await db.get(Application, application)).job_match_id,
                status="needs_owner",
                apply_url="https://careers.acme.com/jobs/2",
                host="careers.acme.com",
                finished_at=NOW - timedelta(minutes=minutes_ago),
            )
        )
        await db.commit()
    assert await _tick() == answer
    assert len(reads.calls) == (answer == "read")


async def test_a_mailbox_that_is_signed_out_is_recorded_and_not_asked_again_at_once(reads):
    await _application()
    choices.remember_mailbox_tracking(on=True)
    reads.error = NotReadable("signed_out")
    assert await _tick() == "not_readable"
    assert choices.mailbox_tracking()["problem"] == (
        "mailbox not readable: sign in again with ./jobpilot setup"
    )
    for minutes in (1, 5, 29):
        assert await _tick(NOW + timedelta(minutes=minutes)) == "wait"
    assert len(reads.calls) == 1
    assert await _tick(NOW + timedelta(minutes=30)) == "not_readable"
    reads.error = None
    assert await _tick(NOW + timedelta(minutes=61)) == "read"
    assert choices.mailbox_tracking()["problem"] == "" and len(reads.calls) == 3


async def test_the_search_starts_at_the_oldest_open_application(reads):
    await _application(sent=NOW - timedelta(days=9))
    await _application(company="Globex", apply_url="https://globex-corp.com/apply")
    choices.remember_mailbox_tracking(on=True)
    assert await _tick() == "read"
    assert reads.calls[0].since == (NOW - timedelta(days=10)).date()
    assert reads.calls[0].email == "ada@gmail.com" and reads.calls[0].fresh_after is None
    assert await _tick(NOW + timedelta(hours=1)) == "read"
    assert reads.calls[1].fresh_after == NOW - timedelta(hours=1)


async def test_private_mail_is_not_stored_and_not_logged(reads, alerts, caplog):
    await _application()
    choices.remember_mailbox_tracking(on=True, last_read=(NOW - timedelta(hours=1)).isoformat())
    reads.rows = [row(*PRIVATE, n=2), row(n=1)]
    with caplog.at_level(logging.DEBUG, logger="backend"):
        assert await _tick() == "read"
    assert [message.from_domain for message in await _rows(GmailMessage)] == ["acme.com"]
    for text in (*PRIVATE, "Acme Recruiting", "jobs@acme.com", "Your application", "ada@"):
        assert text not in _logged(caplog)
    assert "2 rows read on 1 page(s), 1 kept, 1 new" in _logged(caplog)


async def test_the_first_read_sends_no_alert_and_a_later_one_sends_one(reads, alerts):
    application = await _application()
    choices.remember_mailbox_tracking(on=True)
    invitation = dict(subject="Interview invitation", snippet="Are you available on Tuesday?")
    reads.rows = [row(**invitation, n=1)]
    assert await _tick() == "read"
    alerts.assert_not_awaited()
    later = NOW + timedelta(minutes=30)
    reads.rows = [
        row(**invitation, n=2, at=later - timedelta(minutes=5)),
        row(
            subject="Your application: we need additional information",
            n=3,
            at=later - timedelta(minutes=4),
            snippet="Please provide the following documents.",
        ),
        row(subject="Thank you for applying", n=4, at=later - timedelta(minutes=3)),
    ]
    assert await _tick(later) == "read"
    alerts.assert_awaited_once_with("JobPilot", ALERT_TEXT)
    assert len(await _rows(GmailMessage)) == 4
    assert {link.application_id for link in await _rows(ApplicationCorrespondence)} == {application}


async def test_a_row_that_cannot_be_stored_loses_neither_the_others_nor_the_alert(
    reads, alerts, monkeypatch
):
    await _application()
    last = (NOW - timedelta(hours=1)).isoformat()
    choices.remember_mailbox_tracking(on=True, last_read=last)
    reads.rows = [
        row(subject="Interview invitation", snippet="We invite you to an interview.", n=1),
        row(n=2),
        row(subject="Thank you for applying", n=3),
    ]
    store = tracking.store

    async def breaks_once(kept, account):
        if kept.row.message_id.endswith("2"):
            raise RuntimeError("database is locked")
        return await store(kept, account)

    monkeypatch.setattr(tracking, "store", breaks_once)
    assert await _tick() == "read"
    alerts.assert_awaited_once_with("JobPilot", ALERT_TEXT)
    assert len(await _rows(GmailMessage)) == 2
    # The same mail is looked at again by the next read.
    assert choices.mailbox_tracking()["last_read"] == last


@pytest.mark.parametrize(
    "fields",
    [
        {"unread": False},  # The owner has read it.
        {"subject": "Thank you for applying", "snippet": "We received your application."},
        {"subject": "Votre candidature n'a pas été retenue", "snippet": ""},
        {"name": "Acme Recruiting", "address": "hr@talent-mail.net"},  # a look-alike
        {"at": NOW - timedelta(days=1)},  # It was there before the last read.
    ],
)
async def test_what_does_not_ring_the_phone(reads, alerts, fields):
    await _application()
    choices.remember_mailbox_tracking(on=True, last_read=(NOW - timedelta(hours=2)).isoformat())
    reads.rows = [
        row(
            **{
                "subject": "Interview invitation",
                "snippet": "We invite you to an interview.",
                **fields,
            }
        )
    ]
    assert await _tick() == "read"
    assert len(await _rows(GmailMessage)) == 1
    alerts.assert_not_awaited()


@pytest.mark.parametrize(("same", "noted"), [(False, True), (True, False), (None, False)])
async def test_a_mailbox_of_another_address_is_read_and_said(reads, same, noted, caplog):
    await _application()
    choices.remember_mailbox_tracking(on=True)
    reads.rows, reads.same = [row()], same
    reads.mailbox = "" if same is None else "ada@gmail.com" if same else "other@example.org"
    with caplog.at_level(logging.DEBUG, logger="backend"):
        assert await _tick() == "read"
    assert len(await _rows(GmailMessage)) == 1
    assert choices.mailbox_tracking()["other_mailbox"] is noted
    async with AsyncSessionLocal() as db:
        note = (await tracking.status(db))["note"]
    assert note == (
        "this mailbox is not the address on your applications: answers may arrive elsewhere"
        if noted
        else None
    )
    assert "other@example.org" not in _logged(caplog) and "ada@gmail.com" not in _logged(caplog)


def test_due_is_one_attempt_per_interval():
    state = {"last_attempt": NOW.isoformat()}
    assert not tracking.due(state, NOW + timedelta(minutes=29))
    assert tracking.due(state, NOW + timedelta(minutes=30))
    assert tracking.due({}, NOW) and tracking.due({"last_attempt": "broken"}, NOW)
    assert tracking.due(state, NOW - timedelta(days=1))  # The clock was set back.
    zoned = {"last_attempt": "2026-12-28T13:00:00+01:00"}  # NOW, written with a time zone
    assert not tracking.due(zoned, NOW + timedelta(minutes=29))
    assert tracking.due(zoned, NOW + timedelta(minutes=30))


# ── The switch ────────────────────────────────────────────────────────────────


def test_the_switch_in_settings(test_app):
    body = test_app.get("/api/gmail/mailbox").json()
    assert body["on"] is False and body["idle"] is False and body["problem"] is None
    assert "opens no mail" in body["reads"] and "30 minutes" in body["reads"]
    choices.remember_mailbox_tracking(problem=tracking.NOT_READABLE, other_mailbox=True)
    body = test_app.put("/api/gmail/mailbox", json={"on": True}).json()
    assert body["on"] is True and body["problem"] is None and body["note"] is None
    assert choices.mailbox_tracking()["on"] is True
    asyncio.run(_seed_message())
    assert test_app.put("/api/gmail/mailbox", json={"on": False}).json()["on"] is False
    assert len(asyncio.run(_rows(GmailMessage))) == 1  # Switching off deletes nothing.


async def _seed_message():
    async with AsyncSessionLocal() as db:
        db.add(make_gmail_message())
        await db.commit()


def test_the_application_shows_how_a_mail_was_attached(test_app):
    async def seed():
        application = await _application()
        kept = tracking.decide(row(), [acme(id=application)])
        await tracking.store(kept, "ada@gmail.com")
        return application

    application = asyncio.run(seed())
    (message,) = test_app.get(f"/api/correspondence/{application}").json()["messages"]
    assert (message["link_method"], message["category"]) == ("sender_domain", "ats_ack")
    assert test_app.get("/api/correspondence/unlinked").json()["items"] == []


async def test_a_form_records_the_hosts_it_went_through():
    """Mail of the system that a form was sent on can then be told from other mail."""
    from backend.applier import RESULT_AWAITING_USER
    from backend.applier.harness import runner
    from backend.applier.manual_apply import ApplicationResult

    application = await _application(apply_url="https://www.linkedin.com/jobs/view/1")
    async with AsyncSessionLocal() as db:
        match = (await db.get(Application, application)).job_match_id
        request = PrepareRequest(
            job_match_id=match,
            application_id=application,
            status="filling",
            apply_url="https://www.linkedin.com/jobs/view/1",
            host="linkedin.com",
        )
        db.add(request)
        await db.commit()
        request_id = request.id
    state = {"wanted": request_id, "reached": {"www.linkedin.com", "careers.example-ats.io"}}
    await runner._save_request(
        request_id,
        ApplicationResult(status=RESULT_AWAITING_USER, method="assisted", message="ready"),
        state,
    )
    async with AsyncSessionLocal() as db:
        assert (await db.get(PrepareRequest, request_id)).reached_hosts == [
            "careers.example-ats.io",
            "www.linkedin.com",
        ]
        (found,) = await tracking.open_applications(db, NOW)
    assert found.domains == {"example-ats.io"} and found.boards == {"linkedin"}
