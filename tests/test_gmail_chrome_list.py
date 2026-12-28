"""The mail list reader, on a local copy of the list. Every request is routed locally.

The live Gmail page is never loaded here: these tests prove what the reader does with the
structure it expects, and that it keeps nothing when that structure is absent.
"""

from __future__ import annotations

import asyncio
import json
import logging
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from playwright.async_api import async_playwright
from sqlalchemy import select

from backend.browser import choices
from backend.database import AsyncSessionLocal
from backend.gmail import chrome_list
from backend.gmail import mailbox_tracking as tracking
from backend.gmail.chrome_list import NotReadable, read_list, search_url
from backend.models.application import ApplicationEvent
from backend.models.gmail import ApplicationCorrespondence, GmailMessage
from backend.models.user import UserProfile
from backend.utils.time import naive_utc_now
from tests.factories import make_application, make_job, make_job_match

FIXTURE = (Path(__file__).parent / "fixtures/harness/mailbox_list.html").read_text()
FEED = "https://mail.google.com/mail/feed/atom"
LIST = "https://mail.google.com/mail/u/0/"
SESSION = {"name": "SID", "value": "fixture", "domain": ".google.com", "path": "/", "secure": True}
EMAIL = "ada@gmail.com"
SINCE = date(2026, 12, 1)
PRIVATE = {
    "name": "Camille Martin",
    "address": "camille@famille-martin.fr",
    "subject": "Dîner samedi ?",
    "snippet": "On réserve où ?",
}


def _logged(caplog) -> str:
    """What JobPilot's own code logged (the database driver logs its statements in tests)."""
    return "\n".join(r.getMessage() for r in caplog.records if r.name.startswith("backend"))


def message_id(at: datetime, n: int = 1) -> str:
    return format((int((at - datetime(1970, 1, 1)).total_seconds() * 1000) << 20) | n, "x")


def line(
    name="Acme Recruiting",
    address="jobs@acme.com",
    subject="Your application",
    snippet="We received your application.",
    minutes_ago=10,
    unread=True,
    n=1,
    **more,
):
    identity = message_id(naive_utc_now() - timedelta(minutes=minutes_ago), n)
    return {
        "senders": [{"name": name, "address": address}],
        "subject": subject,
        "snippet": snippet,
        "unread": unread,
        "thread": identity,
        "message": identity,
        **more,
    }


def list_page(pages, title="Search results - ada@gmail.com - Gmail"):
    body = FIXTURE.replace("__TITLE__", title).replace(
        "__PAGES__", json.dumps({str(n): rows for n, rows in pages.items()})
    )
    return "text/html", body


def feed(address):
    return "application/atom+xml", (
        f'<feed xmlns="http://purl.org/atom/ns#"><title>Gmail - Inbox for {address}</title></feed>'
    )


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def browser():
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        yield browser
        await browser.close()


@pytest_asyncio.fixture(loop_scope="module")
async def mailbox(browser, monkeypatch):
    monkeypatch.setattr(chrome_list, "LIST_WAIT_S", 2.0)
    context = await browser.new_context(service_workers="block")
    await context.add_cookies([SESSION])
    owner_page = await context.new_page()
    requests = []
    pages = {FEED: feed(EMAIL), LIST: list_page({1: [line()]})}

    async def serve(route):
        url = route.request.url.split("#")[0]
        requests.append(url)
        if url in pages:
            content_type, body = pages[url]
            if isinstance(content_type, int):
                await route.fulfill(status=content_type, headers={"location": body})
            else:
                await route.fulfill(content_type=content_type + "; charset=utf-8", body=body)
        else:
            await route.abort()

    await context.route("**/*", serve)
    yield SimpleNamespace(context=context, owner_page=owner_page, pages=pages, requests=requests)
    await context.close()


async def read(mailbox, **arguments):
    try:
        return await read_list(
            mailbox.context,
            email=arguments.pop("email", EMAIL),
            since=arguments.pop("since", SINCE),
            keep=arguments.pop("keep", lambda row: row),
            **arguments,
        )
    finally:
        # Its own tab is closed, whatever happened; the owner's tab was not touched.
        assert mailbox.context.pages == [mailbox.owner_page]
        assert mailbox.owner_page.url == "about:blank"


def test_the_search_is_limited_by_date_and_leaves_out_the_owners_own_mail():
    assert search_url(0, SINCE) == (
        "https://mail.google.com/mail/u/0/#search/"
        "after%3A2026%2F12%2F01+-in%3Asent+-in%3Adraft+-in%3Achats"
    )
    assert search_url(2, SINCE, 3).startswith("https://mail.google.com/mail/u/2/#search/")
    assert search_url(2, SINCE, 3).endswith("/p3")


@pytest.mark.asyncio(loop_scope="module")
async def test_the_list_is_read_without_opening_a_mail(mailbox):
    mailbox.pages[LIST] = list_page(
        {1: [line(n=1), line(**PRIVATE, unread=False, minutes_ago=60, n=2)]}
    )
    result = await read(mailbox)
    first, second = result.kept
    assert (
        first.sender_name,
        first.sender_address,
        first.subject,
        first.snippet,
        first.unread,
    ) == (
        "Acme Recruiting",
        "jobs@acme.com",
        "Your application",
        "We received your application.",
        True,
    )
    assert abs(first.received - (naive_utc_now() - timedelta(minutes=10))) < timedelta(minutes=1)
    assert (second.sender_address, second.unread) == ("camille@famille-martin.fr", False)
    assert (result.rows, result.pages, result.complete) == (2, 2, True)  # Page 2 was empty.
    assert (result.mailbox, result.same_mailbox) == ("ada@gmail.com", True)
    # A click on a row opens the mail, and the copy would have asked for this address.
    assert not any("/opened" in url for url in mailbox.requests)
    assert all(url.startswith("https://mail.google.com/") for url in mailbox.requests)


@pytest.mark.asyncio(loop_scope="module")
async def test_only_what_the_caller_keeps_leaves_the_reader(mailbox):
    mailbox.pages[LIST] = list_page({1: [line(n=1), line(**PRIVATE, n=2)]})
    result = await read(
        mailbox, keep=lambda row: row.subject if "acme" in row.sender_address else None
    )
    assert result.kept == ["Your application"] and result.rows == 2


@pytest.mark.asyncio(loop_scope="module")
async def test_the_owners_own_mail_and_broken_rows_are_skipped(mailbox):
    answered = line(n=3)  # The owner wrote last: the preview line is their own words.
    answered["senders"] = [
        {"name": "Acme Recruiting", "address": "jobs@acme.com"},
        {"name": "me", "address": "A.da+jobs@googlemail.com"},
    ]
    conversation = line(n=9, subject="Re: Your application")
    conversation["senders"] = [
        {"name": "me", "address": "ada@gmail.com"},
        {"name": "Acme Recruiting", "address": "jobs@acme.com"},
    ]
    own = line(name="me", address="ada@gmail.com", n=4)
    mailbox.pages[LIST] = list_page(
        {
            1: [
                answered,
                conversation,
                own,
                line(n=5, thread="", message=""),
                line(n=6, message="not-a-number"),
                line(n=7, subject=None),
                line(n=8, address="no address"),
            ]
        }
    )
    result = await read(mailbox)
    assert [(row.sender_address, row.subject) for row in result.kept] == [
        ("jobs@acme.com", "Re: Your application")
    ]


@pytest.mark.asyncio(loop_scope="module")
@pytest.mark.parametrize("where", ["no session", "everywhere", "list"])
async def test_a_signed_out_mailbox_is_not_readable_and_nothing_is_typed(mailbox, where):
    if where == "no session":
        await mailbox.context.clear_cookies()
    elif where == "everywhere":
        mailbox.pages[FEED] = (302, "https://accounts.google.com/ServiceLogin")
        mailbox.pages[LIST] = (302, "https://accounts.google.com/v3/signin/identifier")
    else:
        mailbox.pages[LIST] = (302, "https://accounts.google.com/v3/signin/identifier")
    with pytest.raises(NotReadable, match="signed_out"):
        await read(mailbox)
    # Google's sign-in page is refused before the request leaves: there is no page to act on.
    assert not any("accounts.google.com" in url for url in mailbox.requests)
    assert (where == "no session") == (mailbox.requests == [])


@pytest.mark.asyncio(loop_scope="module")
@pytest.mark.parametrize(
    "body",
    [
        "<h1>Before you continue to Gmail</h1><form><input name=q><button>I agree</button></form>",
        "<div role='main'><iframe title='reCAPTCHA'></iframe><input type=checkbox></div>",
        "<div role='main'><table><tr class='zA'><td>Acme</td><td>Your application</td></tr>"
        "</table></div>",  # rows, in a structure that the reader does not know
        "",
    ],
)
async def test_an_unexpected_page_is_not_readable_and_keeps_nothing(mailbox, body):
    mailbox.pages[LIST] = ("text/html", body)
    kept = []
    with pytest.raises(NotReadable, match="no_list"):
        await read(mailbox, keep=kept.append)
    assert kept == []


@pytest.mark.asyncio(loop_scope="module")
async def test_another_list_than_the_search_is_not_read(mailbox):
    content_type, body = list_page({1: [line()]})
    mailbox.pages[LIST] = (
        content_type,
        body.replace("<script>", "<script>location.hash = 'inbox';", 1),
    )
    kept = []
    with pytest.raises(NotReadable, match="other_list"):
        await read(mailbox, keep=kept.append)
    assert kept == []


@pytest.mark.asyncio(loop_scope="module")
async def test_an_empty_search_is_read_as_empty(mailbox):
    mailbox.pages[LIST] = list_page({1: []})
    result = await read(mailbox)
    assert (result.kept, result.rows, result.pages) == ([], 0, 1)
    assert mailbox.requests.count(LIST) == 1


@pytest.mark.asyncio(loop_scope="module")
@pytest.mark.parametrize(
    ("signed_in", "title", "same"),
    [
        ("other@example.org", "Search results - other@example.org - Gmail", False),
        ("other@example.org", "Search results - Gmail", None),  # Gmail names no mailbox.
        ("ada@gmail.com", "Search results - A.da@googlemail.com - Gmail", True),
    ],
)
async def test_a_mailbox_of_another_address_is_read_and_reported(
    mailbox, signed_in, title, same, caplog
):
    mailbox.pages[FEED] = feed(signed_in)
    mailbox.pages[LIST] = list_page({1: [line()]}, title=title)
    with caplog.at_level(logging.DEBUG, logger="backend"):
        result = await read(mailbox)
    assert result.same_mailbox is same and len(result.kept) == 1
    assert "other@example.org" not in _logged(caplog) and EMAIL not in _logged(caplog)


@pytest.mark.asyncio(loop_scope="module")
async def test_the_applicants_mailbox_is_read_when_it_is_not_the_first(mailbox):
    mailbox.pages[FEED] = feed("other@example.org")
    mailbox.pages["https://mail.google.com/mail/u/1/feed/atom"] = feed(EMAIL)
    mailbox.pages["https://mail.google.com/mail/u/1/"] = list_page({1: [line()]})
    del mailbox.pages[LIST]
    result = await read(mailbox)
    assert result.same_mailbox is True and len(result.kept) == 1


@pytest.mark.asyncio(loop_scope="module")
async def test_older_pages_are_read_only_while_the_mail_is_new(mailbox):
    mailbox.pages[LIST] = list_page(
        {
            1: [line(n=1, minutes_ago=5), line(n=2, minutes_ago=20)],
            2: [line(n=3, minutes_ago=90)],
            3: [line(n=4, minutes_ago=500)],
        }
    )
    first = await read(mailbox)  # The first read: every page, up to the limit.
    assert (len(first.kept), first.pages, first.complete) == (4, 3, False)
    recent = await read(mailbox, fresh_after=naive_utc_now() - timedelta(minutes=30))
    assert (len(recent.kept), recent.pages, recent.complete) == (3, 2, True)
    last = await read(mailbox, fresh_after=naive_utc_now() - timedelta(minutes=10))
    assert (len(last.kept), last.pages) == (2, 1)


@pytest.mark.asyncio(loop_scope="module")
async def test_a_read_that_is_stopped_closes_its_tab(mailbox, monkeypatch):
    monkeypatch.setattr(chrome_list, "LIST_WAIT_S", 60.0)
    mailbox.pages[LIST] = ("text/html", "<p>Loading…</p>")
    task = asyncio.create_task(read(mailbox))
    await asyncio.sleep(1.5)
    assert len(mailbox.context.pages) == 2
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


# ── From the list to the application ──────────────────────────────────────────


@pytest.mark.asyncio(loop_scope="module")
async def test_a_reply_goes_from_the_list_to_its_application(mailbox, monkeypatch, caplog):
    now = naive_utc_now()
    async with AsyncSessionLocal() as db:
        job = make_job(
            company="Acme",
            title="Robotics Engineer",
            apply_url="https://careers.acme.com/jobs/1",
            unique=True,
        )
        db.add(job)
        await db.flush()
        match = make_job_match(job_id=job.id)
        db.add(match)
        await db.flush()
        application = make_application(
            method="auto",
            status="applied",
            job_match_id=match.id,
            applied_at=now - timedelta(days=3),
        )
        db.add_all([application, UserProfile(id=1, full_name="Ada Example", email=EMAIL)])
        await db.commit()
        application_id = application.id
    choices.remember_mailbox_tracking(on=True, last_read=(now - timedelta(hours=1)).isoformat())
    mailbox.pages[LIST] = list_page(
        {
            1: [
                line(
                    subject="Invitation to an interview",
                    n=1,
                    snippet="We would like to invite you to an interview for Robotics Engineer.",
                ),
                line(**PRIVATE, n=2),
                line(
                    name="Acme Recruiting",
                    address="hr@talent-mail.net",
                    n=3,
                    subject="Interview invitation",
                    snippet="Click here to confirm your interview.",
                ),
            ]
        }
    )
    notify = AsyncMock(return_value=True)
    monkeypatch.setattr(tracking, "notify_text", notify)

    @asynccontextmanager
    async def chrome():
        yield mailbox.context

    app = SimpleNamespace(state=SimpleNamespace(apply_engine=SimpleNamespace(busy=False)))
    with caplog.at_level(logging.DEBUG, logger="backend"):
        assert await tracking.tick(app, open_chrome=chrome) == "read"
    assert mailbox.context.pages == [mailbox.owner_page]
    async with AsyncSessionLocal() as db:
        messages = (
            (await db.execute(select(GmailMessage).order_by(GmailMessage.from_domain)))
            .scalars()
            .all()
        )
        links = (await db.execute(select(ApplicationCorrespondence))).scalars().all()
        events = (await db.execute(select(ApplicationEvent))).scalars().all()
    # The employer's mail and the look-alike are stored; the private mail is nowhere.
    assert [m.from_domain for m in messages] == ["acme.com", "talent-mail.net"]
    assert all(m.category == "interview_invite" and m.account_email == EMAIL for m in messages)
    # Only the mail from the site of the form is on the application, and only it alerts.
    assert [(link.application_id, link.message_id, link.link_method) for link in links] == [
        (application_id, messages[0].id, "sender_domain")
    ]
    assert [event.event_type for event in events] == ["mail"]
    notify.assert_awaited_once_with("JobPilot", "An employer answered. Open your mail.")
    for text in PRIVATE.values():
        assert text not in _logged(caplog)
    assert not any("/opened" in url for url in mailbox.requests)
