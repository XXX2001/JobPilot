"""The posting reader of the signed-in JobPilot Chrome, on an invented posting page.

Every request is routed to a local answer, and the browser of these tests resolves no host
name at all: a request that no route answers (the next page of a redirect is one) fails
inside the browser. The live site is never loaded here. These tests prove what the reader
does with the structure it expects, that it stops at a page that is not the posting, and
that it never leaves a tab behind.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from playwright.async_api import async_playwright
from sqlalchemy import select

from backend.browser import choices, chrome, sessions
from backend.config import settings
from backend.database import AsyncSessionLocal
from backend.models.job import HostBudget
from backend.scraping import budget, chrome_reader
from backend.scraping.chrome_reader import ChromePostings, NoAnswer, Objection, read_page

FIXTURE = (Path(__file__).parent / "fixtures/boards/linkedin_member_posting.html").read_text()
SITE = "https://www.linkedin.com"
POSTING = f"{SITE}/jobs/view/4100000001/"
KEY = "linkedin.com#signed-in"
SESSION = {
    "name": "li_at",
    "value": "fixture",
    "domain": ".linkedin.com",
    "path": "/",
    "secure": True,
}
NO_TEXT = (
    "<html><head><title>Jobs | LinkedIn</title></head><body><main>Nothing</main></body></html>"
)


def html(body: str, title: str = "LinkedIn"):
    return "text/html", f"<html><head><title>{title}</title></head><body>{body}</body></html>"


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def browser():
    async with async_playwright() as pw:
        # No name resolves: a route answers, or the request fails before it leaves.
        browser = await pw.chromium.launch(
            headless=True, args=["--host-resolver-rules=MAP * ~NOTFOUND"]
        )
        yield browser
        await browser.close()


@pytest_asyncio.fixture(loop_scope="module")
async def site(browser, monkeypatch):
    monkeypatch.setattr(chrome_reader, "TEXT_WAIT_S", 2.0)
    context = await browser.new_context(service_workers="block")
    await context.add_cookies([SESSION])
    owner_page = await context.new_page()
    requests: list[tuple[str, str]] = []
    pages = {POSTING: ("text/html", FIXTURE)}

    async def serve(route):
        url = route.request.url
        requests.append((route.request.method, url))
        answer = pages.get(url)
        if answer is None:
            await route.abort()
        elif answer[0] in (301, 302):
            await route.fulfill(status=answer[0], headers={"location": answer[1]})
        elif isinstance(answer[0], int):
            await route.fulfill(
                status=answer[0], content_type="text/html; charset=utf-8", body=answer[1]
            )
        else:
            await route.fulfill(content_type=answer[0] + "; charset=utf-8", body=answer[1])

    await context.route("**/*", serve)
    yield SimpleNamespace(context=context, owner_page=owner_page, pages=pages, requests=requests)
    await context.close()


async def read(site, url: str = POSTING):
    try:
        return await read_page(site.context, url, "linkedin")
    finally:
        # Its own tab is closed, whatever happened; the owner's tab was not touched. The
        # page was only asked for: nothing was sent to it.
        assert site.context.pages == [site.owner_page]
        assert site.owner_page.url == "about:blank"
        assert {method for method, _url in site.requests} <= {"GET"}


@pytest.mark.asyncio(loop_scope="module")
async def test_the_posting_is_read_and_the_tab_is_closed(site):
    posting = await read(site)
    assert posting.text.startswith("**About the role**") and posting.text.endswith("#robotics")
    assert "builds robot arms" not in posting.text  # the company's own text
    assert posting.apply_method == "external"
    assert [url for _method, url in site.requests] == [POSTING]  # one page, no link followed


@pytest.mark.asyncio(loop_scope="module")
async def test_a_description_that_the_page_draws_late_is_waited_for(site):
    late = FIXTURE.replace('data-testid="expandable-text-box"', 'data-late="box"').replace(
        "</body>",
        "<script>setTimeout(() => document.querySelectorAll('[data-late]').forEach(e => "
        "e.setAttribute('data-testid', 'expandable-text-box')), 700)</script></body>",
    )
    site.pages[POSTING] = ("text/html", late)
    assert (await read(site)).text.endswith("#robotics")


@pytest.mark.parametrize(
    "path, note",
    [
        ("/login?session_redirect=%2Fjobs%2Fview%2F4100000001%2F", "a sign-in page"),
        ("/uas/login?fromSignIn=true", "a sign-in page"),
        ("/authwall?trk=x", "a sign-in page"),
        ("/signup/cold-join?session_redirect=x", "a sign-in page"),
        ("/checkpoint/challenge/AbCd", "a check page"),
    ],
)
@pytest.mark.asyncio(loop_scope="module")
async def test_a_sign_in_or_check_page_is_an_objection_and_is_never_loaded(site, path, note):
    site.pages[POSTING] = (302, SITE + path)
    with pytest.raises(Objection) as objection:
        await read(site)
    assert objection.value.note == note
    # The page it leads to is refused before the request leaves: there is nothing to act on.
    assert [url for _method, url in site.requests] == [POSTING]


@pytest.mark.asyncio(loop_scope="module")
async def test_a_posting_that_sends_the_tab_to_the_sign_in_page_later_is_an_objection(site):
    site.pages[POSTING] = (
        "text/html",
        NO_TEXT.replace(
            "</body>",
            "<script>setTimeout(() => { location.href = '/login'; }, 300)</script></body>",
        ),
    )
    with pytest.raises(Objection) as objection:
        await read(site)
    assert objection.value.note == "a sign-in page"


@pytest.mark.asyncio(loop_scope="module")
async def test_a_page_that_no_route_answers_cannot_leave_this_browser(site):
    # The second page of a redirect inside the site is not refused by the reader, and no
    # route of these tests sees it. It fails in the browser: these tests reach no site.
    site.pages[POSTING] = (302, f"{SITE}/jobs/view/4100000002/")
    with pytest.raises(NoAnswer):
        await read(site)
    assert [url for _method, url in site.requests] == [POSTING]


@pytest.mark.parametrize("status", [429, 999, 403, 401])
@pytest.mark.asyncio(loop_scope="module")
async def test_a_refusing_status_is_an_objection(site, status):
    site.pages[POSTING] = (status, "<title>Request denied</title>")
    with pytest.raises(Objection) as objection:
        await read(site)
    assert objection.value.note == f"HTTP {status}"


@pytest.mark.parametrize(
    "page, note",
    [
        (
            html("<main><input type='password' name='session_password'></main>", "LinkedIn"),
            "a sign-in page",
        ),
        (
            html("<main><p>Let's do a quick check</p></main>", "Security check | LinkedIn"),
            "a check page",
        ),
    ],
)
@pytest.mark.asyncio(loop_scope="module")
async def test_a_page_at_the_posting_s_address_that_asks_to_sign_in_or_checks_is_an_objection(
    site, page, note
):
    site.pages[POSTING] = page
    with pytest.raises(Objection) as objection:
        await read(site)
    assert objection.value.note == note


def shown_at(path: str) -> tuple[str, str]:
    """The invented posting page, which then shows another address, as the site's own
    script can: no page is asked for."""
    script = f"<script>history.replaceState(null, '', '{path}')</script></body>"
    return "text/html", FIXTURE.replace("</body>", script)


@pytest.mark.asyncio(loop_scope="module")
async def test_a_page_that_is_not_the_posting_is_not_read(site):
    # A posting that is gone, a page without a description, another posting, another page
    # that holds a description: none of them is the text of the posting that was asked for.
    site.pages[POSTING] = (404, "<title>Not found</title>")
    assert await read(site) is None
    site.pages[POSTING] = ("text/html", NO_TEXT)
    assert await read(site) is None
    site.pages[POSTING] = shown_at("/jobs/view/4100000002/")
    assert await read(site) is None
    site.pages[POSTING] = shown_at("/jobs/search-results/?currentJobId=4100000001")
    assert await read(site) is None
    site.pages[POSTING] = shown_at("/jobs/view/4100000001/?refId=x")  # the posting itself
    assert (await read(site)).text.endswith("#robotics")
    assert [url for _method, url in site.requests] == [POSTING] * 5


@pytest.mark.asyncio(loop_scope="module")
async def test_a_posting_that_leads_to_another_site_is_not_followed(site):
    site.pages[POSTING] = (302, "https://careers.example-robots.example/jobs/42")
    assert await read(site) is None
    assert [url for _method, url in site.requests] == [POSTING]


@pytest.mark.asyncio(loop_scope="module")
async def test_a_page_that_does_not_load_says_nothing_about_the_site(site):
    site.pages[POSTING] = (503, "<title>Service unavailable</title>")
    with pytest.raises(NoAnswer):
        await read(site)
    del site.pages[POSTING]  # the request fails
    with pytest.raises(NoAnswer):
        await read(site)


@pytest.mark.asyncio(loop_scope="module")
async def test_a_read_that_is_stopped_closes_its_tab(site, monkeypatch):
    monkeypatch.setattr(chrome_reader, "TEXT_WAIT_S", 60.0)
    site.pages[POSTING] = ("text/html", NO_TEXT)
    task = asyncio.create_task(read(site))
    await asyncio.sleep(1.5)
    assert len(site.context.pages) == 2
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


# ── With the budget, the sign-in and the forms ────────────────────────────────


@pytest.fixture
def reader(site, monkeypatch):
    """The reader as the search plan uses it, on the local pages."""
    choices.remember_sites(["linkedin"])
    monkeypatch.setattr(settings, "CHROME_READ_GAP_SECONDS", (120, 300))
    monkeypatch.setattr(chrome, "running_endpoint", lambda: {"port": 1})
    monkeypatch.setattr(sessions, "note_state", AsyncMock())
    app = SimpleNamespace(state=SimpleNamespace(apply_engine=SimpleNamespace(busy=False)))

    @asynccontextmanager
    async def open_chrome():
        yield site.context

    return ChromePostings(app, open_chrome)


async def budget_row() -> HostBudget | None:
    async with AsyncSessionLocal() as db:
        return (await db.scalars(select(HostBudget).where(HostBudget.host == KEY))).first()


def only_the_owners_tab(site) -> bool:
    return site.context.pages == [site.owner_page] and site.owner_page.url == "about:blank"


@pytest.mark.asyncio(loop_scope="module")
async def test_a_read_uses_the_budget_of_the_signed_in_reads(site, reader):
    assert await reader.state(POSTING) == chrome_reader.READY
    outcome = await reader.read(POSTING)
    assert outcome.kind == "read" and outcome.posting.text.endswith("#robotics")
    row = await budget_row()
    assert (row.day_count, row.day_enriched, row.last_note) == (1, 1, "read")
    assert await reader.state(POSTING) == chrome_reader.WAIT  # the wait between two reads
    with pytest.raises(budget.BudgetWait):
        await reader.read(POSTING)
    assert len(site.requests) == 1 and only_the_owners_tab(site)
    # The signed-out budget of the site was not touched.
    assert await budget.waits("linkedin.com") is None


@pytest.mark.asyncio(loop_scope="module")
async def test_a_chrome_that_is_signed_out_opens_no_page_and_uses_no_read(site, reader):
    await site.context.clear_cookies()
    assert (await reader.read(POSTING)).kind == "away"
    assert site.requests == [] and await budget_row() is None and only_the_owners_tab(site)
    sessions.note_state.assert_awaited_once_with("linkedin", "signed_out")  # the owner is told
    assert await reader.state(POSTING) == chrome_reader.AWAY


@pytest.mark.asyncio(loop_scope="module")
async def test_a_site_the_owner_did_not_allow_is_off(site, reader):
    choices.remember_sites(["indeed"])
    assert await reader.state(POSTING) == chrome_reader.OFF
    assert await reader.state("https://www.indeed.com/viewjob?jk=1") == chrome_reader.OFF


@pytest.mark.asyncio(loop_scope="module")
async def test_an_objection_stops_the_reader_for_a_day(site, reader):
    site.pages[POSTING] = (302, f"{SITE}/checkpoint/challenge/AbCd")
    outcome = await reader.read(POSTING)
    assert (outcome.kind, outcome.note, outcome.tried) == ("objection", "a check page", False)
    row = await budget_row()
    assert row.blocked_until - budget._now() > timedelta(hours=23, minutes=59)
    assert row.last_note == "a check page"
    assert await reader.state(POSTING) == chrome_reader.AWAY
    with pytest.raises(budget.BudgetWait):
        await reader.read(POSTING)
    assert len(site.requests) == 1 and only_the_owners_tab(site)  # the posting, once


@pytest.mark.asyncio(loop_scope="module")
async def test_a_form_that_starts_during_a_read_gets_the_chrome_back(site, reader, monkeypatch):
    monkeypatch.setattr(chrome_reader, "TEXT_WAIT_S", 60.0)
    monkeypatch.setattr(chrome_reader.quiet, "BUSY_POLL_S", 0.05)
    site.pages[POSTING] = ("text/html", NO_TEXT)  # the description never comes

    async def a_form_starts():
        await asyncio.sleep(1.0)
        assert len(site.context.pages) == 2  # the read is under way
        reader.app.state.apply_engine.busy = True

    starting = asyncio.create_task(a_form_starts())
    outcome = await asyncio.wait_for(reader.read(POSTING), 10)
    await starting
    assert outcome.kind == "busy" and only_the_owners_tab(site)
    row = await budget_row()
    assert row.blocked_until is None and row.last_note == "a form started"
    assert await reader.state(POSTING) == chrome_reader.WAIT
    # While the form has the Chrome, nothing is opened at all.
    requests = len(site.requests)
    reader.app.state.apply_engine.busy = True
    async with AsyncSessionLocal() as db:
        await db.delete(await db.get(HostBudget, KEY))
        await db.commit()
    assert await reader.state(POSTING) == chrome_reader.WAIT
    assert (await reader.read(POSTING)).kind == "busy"
    assert len(site.requests) == requests and await budget_row() is None
