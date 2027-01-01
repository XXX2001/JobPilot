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
from datetime import date, timedelta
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
from backend.scraping import boards, budget, chrome_reader, site_map
from backend.scraping.chrome_reader import (
    ChromePostings,
    Gone,
    NoAnswer,
    NotOpened,
    Objection,
    Unread,
    read_page,
)
from backend.scraping.known_sites import SITES, Query

FIXTURE = (Path(__file__).parent / "fixtures/boards/linkedin_member_posting.html").read_text()
SITE = "https://www.linkedin.com"
POSTING = f"{SITE}/jobs/view/4100000001/"
RESULTS = SITES["linkedin"].signed_in.address(Query("lab technician", "France"))
KEY = "linkedin.com#signed-in"
SESSION = {
    "name": "li_at",
    "value": "fixture",
    "domain": ".www.linkedin.com",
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


DESCRIPTION = SITES["linkedin"].posting.text


async def read(site, url: str = POSTING, seen: list[str] | None = None):
    try:
        page = await read_page(site.context, url, seen, DESCRIPTION)
        text = await site_map.read_posting(page, url, "linkedin") if page else ""
        return boards.MemberPosting(text, boards.linkedin_apply_method(page)) if text else None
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
    # The company's own text box is drawn first; the description comes later. The first
    # box of the page is not the sign that the description is there.
    late = FIXTURE.replace('data-testid="expandable-text-box"', 'data-late="box"', 1).replace(
        "</body>",
        "<script>setTimeout(() => document.querySelector('[data-late]')"
        ".setAttribute('data-testid', 'expandable-text-box'), 1500)</script></body>",
    )
    assert late.count('data-testid="expandable-text-box"') == 1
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
    seen: list[str] = []
    with pytest.raises(Objection) as objection:
        await read(site, seen=seen)
    # The page it leads to is refused before the request leaves: there is nothing to act
    # on. In this browser a page that was let through would fail to load, which is "no
    # answer", not an objection.
    assert objection.value.note == note
    assert seen == [note]  # known before the tab is closed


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
    for status in (404, 410):
        site.pages[POSTING] = (status, "<title>Not found</title>")
        with pytest.raises(Gone):
            await read(site)
    site.pages[POSTING] = ("text/html", NO_TEXT)
    assert await read(site) is None
    site.pages[POSTING] = shown_at("/jobs/view/4100000002/")
    assert await read(site) is None
    site.pages[POSTING] = shown_at("/jobs/search-results/?currentJobId=4100000001")
    assert await read(site) is None
    site.pages[POSTING] = shown_at("/jobs/view/4100000001/?refId=x")  # the posting itself
    assert (await read(site)).text.endswith("#robotics")
    assert [url for _method, url in site.requests] == [POSTING] * 6


@pytest.mark.asyncio(loop_scope="module")
async def test_a_posting_that_leads_to_another_site_is_not_followed(site):
    # Refused by the reader: a page that was let through would be "no answer" here.
    site.pages[POSTING] = (302, "https://careers.example-robots.example/jobs/42")
    assert await read(site) is None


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
    assert await reader.hold(POSTING) is None
    assert (await reader.read(POSTING)).text.endswith("#robotics")
    row = await budget_row()
    assert (row.day_count, row.day_enriched, row.last_note) == (1, 1, "read")
    assert (await reader.hold(POSTING)).kind == "pace"  # the wait between two reads
    with pytest.raises(budget.BudgetWait):
        await reader.read(POSTING)
    assert len(site.requests) == 1 and only_the_owners_tab(site)
    # The signed-out budget of the site was not touched.
    assert await budget.waits("linkedin.com") is None


@pytest.mark.asyncio(loop_scope="module")
async def test_a_results_page_is_read_inside_the_same_budget(site, reader, monkeypatch):
    monkeypatch.setattr(chrome_reader, "RESULTS_STILL_S", 0.6)
    url = RESULTS
    site.pages[url] = html("<div id=a>One job</div><script>setTimeout(() => "
                           "{document.body.append('a late job')}, 400)</script>")
    assert "a late job</body>" in await reader.search(url, "linkedin")
    row = await budget_row()
    assert (row.day_count, row.day_enriched, row.last_note) == (1, 0, "read")
    assert (await reader.hold(POSTING)).kind == "pace"  # a posting waits for its turn too
    assert [u for _m, u in site.requests] == [url] and only_the_owners_tab(site)


@pytest.mark.asyncio(loop_scope="module")
async def test_the_jobs_home_page_instead_of_results_is_not_read(site, reader, monkeypatch):
    monkeypatch.setattr(chrome_reader, "RESULTS_STILL_S", 0.6)
    url = RESULTS
    site.pages[url] = html("Jobs for you<script>history.replaceState(0, '', '/jobs/')</script>")
    assert await reader.search(url, "linkedin") == Unread()


@pytest.mark.asyncio(loop_scope="module")
async def test_a_check_page_instead_of_results_stops_the_site_for_a_day(site, reader):
    url = RESULTS
    site.pages[url] = (302, SITE + "/checkpoint/challenge/AbCd")
    assert (await reader.search(url, "linkedin")).note == "a check page"
    assert (await reader.hold(POSTING)).kind == "stopped"
    assert [u for _m, u in site.requests] == [url] and only_the_owners_tab(site)


def test_the_searches_start_at_another_time_each_day():
    days = [date(2027, 1, d) for d in range(1, 29)]
    starts = [chrome_reader.search_start("linkedin", day) for day in days]
    assert all(8 <= s.hour < 15 and s.date() == d for s, d in zip(starts, days, strict=True))
    assert len({(s.hour, s.minute) for s in starts}) > 20
    assert not chrome_reader.search_hours("linkedin", starts[0] - timedelta(minutes=1))
    assert chrome_reader.search_hours("linkedin", starts[0])
    assert not chrome_reader.search_hours("linkedin", starts[0].replace(hour=20, minute=0))


@pytest.mark.asyncio(loop_scope="module")
async def test_a_chrome_that_is_signed_out_opens_no_page_and_uses_no_read(site, reader):
    await site.context.clear_cookies()
    assert await reader.read(POSTING) == NotOpened()
    assert site.requests == [] and await budget_row() is None and only_the_owners_tab(site)
    sessions.note_state.assert_awaited_once_with("linkedin", "signed_out")  # the owner is told
    assert (await reader.hold(POSTING)).kind == "away"


@pytest.mark.asyncio(loop_scope="module")
async def test_a_site_the_owner_did_not_allow_is_off(site, reader):
    choices.remember_sites(["indeed"])
    assert not reader.allowed(POSTING)
    assert not reader.allowed("https://www.indeed.com/viewjob?jk=1")  # no reader for it


@pytest.mark.asyncio(loop_scope="module")
async def test_an_objection_stops_the_reader_for_a_day(site, reader):
    site.pages[POSTING] = (302, f"{SITE}/checkpoint/challenge/AbCd")
    outcome = await reader.read(POSTING)
    assert (outcome.note, outcome.tried) == ("a check page", False)
    row = await budget_row()
    assert row.blocked_until - budget._now() > timedelta(hours=23, minutes=59)
    assert row.last_note == "a check page"
    assert (await reader.hold(POSTING)).kind == "stopped"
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
    assert outcome == NotOpened() and only_the_owners_tab(site)
    row = await budget_row()
    assert row.blocked_until is None and row.last_note == "a form started"
    assert (await budget.waits(KEY)).kind == "gap"
    # While the form has the Chrome, nothing is opened at all.
    requests = len(site.requests)
    reader.app.state.apply_engine.busy = True
    async with AsyncSessionLocal() as db:
        await db.delete(await db.get(HostBudget, KEY))
        await db.commit()
    assert "a form has" in (await reader.hold(POSTING)).why
    assert await reader.read(POSTING) == NotOpened()
    assert len(site.requests) == requests and await budget_row() is None


@pytest.mark.asyncio(loop_scope="module")
async def test_a_read_is_not_started_once_a_form_has_the_chrome():
    started = []

    async def a_read():
        started.append(True)

    with pytest.raises(KeyError):
        await chrome_reader.quiet.until_stopped(a_read(), lambda: KeyError("a form"))
    assert started == []


@pytest.mark.asyncio(loop_scope="module")
async def test_a_form_left_to_the_owner_a_moment_ago_keeps_the_chrome_theirs(
    site, reader, monkeypatch
):
    monkeypatch.setattr(chrome_reader.quiet, "handed_over", AsyncMock(return_value=True))
    assert "a form has" in (await reader.hold(POSTING)).why
    assert await reader.read(POSTING) == NotOpened()  # also when it is asked all the same
    assert site.requests == [] and await budget_row() is None and only_the_owners_tab(site)


def test_forms_that_stop_one_after_the_other_leave_the_search_a_turn():
    """Live 2027-01-01: each form kept the Chrome longer than the gap to the next one."""
    shortest_gap = type(settings).model_fields["SAME_HOST_GAP_SECONDS"].default[0]
    longest_read_gap = type(settings).model_fields["CHROME_READ_GAP_SECONDS"].default[1]
    kept = chrome_reader.quiet.HANDED_OVER_MINUTES * 60
    assert kept + longest_read_gap <= shortest_gap


@pytest.mark.asyncio(loop_scope="module")
async def test_an_objection_found_just_before_a_form_starts_still_stops_the_reader(
    site, reader, monkeypatch
):
    monkeypatch.setattr(chrome_reader.quiet, "BUSY_POLL_S", 0.05)

    async def a_read_that_is_cut_while_its_tab_closes(context, url, seen, path):
        seen.append("a check page")  # found; the tab is still closing when the form starts
        reader.app.state.apply_engine.busy = True
        await asyncio.sleep(5)
        raise Objection("a check page")

    monkeypatch.setattr(chrome_reader, "read_page", a_read_that_is_cut_while_its_tab_closes)
    outcome = await asyncio.wait_for(reader.read(POSTING), 3)
    assert outcome.note == "a check page"
    assert (await budget_row()).blocked_until - budget._now() > timedelta(hours=23, minutes=59)


@pytest.mark.asyncio(loop_scope="module")
async def test_a_posting_stored_with_a_country_host_is_opened_where_the_session_is(site, reader):
    # The session cookie belongs to the main host. On the country host the owner would be
    # signed out, and the public page there asks to sign in.
    stored = (
        "https://fr.linkedin.com/jobs/view/robotics-engineer-at-example-robots-4100000001?trk=x"
    )
    assert await reader.hold(stored) is None
    assert (await reader.read(stored)).text.endswith("#robotics")
    assert [url for _method, url in site.requests] == [POSTING]
    # An address that is not a posting is not for this reader.
    results = f"{SITE}/jobs/search-results/?currentJobId=4100000001"
    assert await reader.read(results) == NotOpened()


@pytest.mark.asyncio(loop_scope="module")
async def test_postings_that_are_gone_do_not_stop_the_reader_and_unknown_pages_do(
    site, reader, monkeypatch
):
    monkeypatch.setattr(settings, "CHROME_READ_GAP_SECONDS", (0, 0))
    for status in (404, 410, 404):
        site.pages[POSTING] = (status, "<title>Not found</title>")
        assert await reader.read(POSTING) == Unread()
    row = await budget_row()
    assert row.blocked_until is None and row.last_note == "gone"
    assert await reader.hold(POSTING) is None
    # A page at the posting's address without a description, twice in a row: the layout
    # changed, or the site shows a notice that the reader does not know.
    site.pages[POSTING] = ("text/html", NO_TEXT)
    assert (await reader.read(POSTING)).page == NO_TEXT
    outcome = await reader.read(POSTING)
    assert (outcome.note, outcome.tried) == ("pages without a description", True)
    assert (await reader.hold(POSTING)).kind == "stopped"


NEW_LAYOUT = f"<h1>Technician</h1><section id=about>{'You repair robots. ' * 20}</section>"


@pytest.mark.asyncio(loop_scope="module")
async def test_a_new_layout_is_learnt_at_its_first_page_and_a_notice_stops_at_once(
    site, reader, monkeypatch, tmp_path
):
    monkeypatch.setattr(settings, "jobpilot_data_dir", str(tmp_path))
    monkeypatch.setattr(settings, "CHROME_READ_GAP_SECONDS", (0, 0))
    monkeypatch.setattr(chrome_reader, "TEXT_WAIT_S", 0.5)
    answers = [{"kind": "posting", "text": "//section[@id='about']"}, {"kind": "wall", "text": ""}]
    monkeypatch.setattr(site_map, "ask_model", ask := AsyncMock(side_effect=answers))
    site.pages[POSTING] = html(NEW_LAYOUT)
    for _ in range(3):  # one question, and the later pages need no model
        assert (await reader.read(POSTING, "Technician")).text.startswith("You repair robots.")
    assert ask.await_count == 1
    # Words that no list of JobPilot knows, in any language: the model says what the page is.
    site.pages[POSTING] = html("<p>Tu cuenta tiene una restricción temporal</p>")
    assert (await reader.read(POSTING, "Technician")).note == "a notice"
    assert (await reader.hold(POSTING)).kind == "stopped"
    # An account that the site stopped is not followed by a request without it.
    assert (await budget.waits("linkedin.com")).kind == "refused"
    with pytest.raises(budget.BudgetWait):
        await budget.reserve(POSTING)


@pytest.mark.asyncio(loop_scope="module")
async def test_another_board_is_read_only_where_the_owner_named_it_for_searches(
    site, reader, monkeypatch, tmp_path
):
    monkeypatch.setattr(settings, "jobpilot_data_dir", str(tmp_path))
    monkeypatch.setattr(settings, "CHROME_READ_GAP_SECONDS", (0, 0))
    monkeypatch.setattr(chrome_reader, "RESULTS_STILL_S", 0.6)
    job = "https://fr.indeed.com/viewjob?jk=abcdef0123456789"
    choices.remember_sites(["indeed"])  # for its forms
    assert not reader.allowed(job)
    monkeypatch.setattr(settings, "CHROME_SEARCH_SITES", ("indeed",))
    assert reader.allowed(job) and reader.searches("indeed")
    results = SITES["indeed"].signed_out.address(Query("technician", "France"))
    site.pages[results] = html("<p>One job</p>")
    # No cookie proves the sign-in of this site: naming it says that the owner signed in.
    assert "One job" in await reader.search(results, "indeed")
    monkeypatch.setattr(site_map, "ask_model", AsyncMock(
        return_value={"kind": "posting", "text": "//section[@id='about']"}))
    site.pages[job] = html(NEW_LAYOUT)
    assert (await reader.read(job, "Technician")).text.startswith("You repair robots.")
    assert await budget.waits("indeed.com") is None and "indeed.com#signed-in" in (
        await budget.snapshot())


# ── Fix 3: the signed-in navigation boundary is an explicit host allowlist ────


def test_navigation_is_authorized_only_for_the_exact_https_host():
    # ``budget.site_key`` is for accounting: it folds a board's country domains and ignores
    # the scheme and the port, so it must not decide whether signed-in navigation is allowed.
    assert budget.site_key("https://fr.linkedin.com/x") == budget.site_key(POSTING)
    assert budget.site_key("https://www.linkedin.com:8443/x") == budget.site_key(POSTING)
    # The real boundary: same host, the https scheme, the default port.
    assert chrome_reader._authorized(POSTING, POSTING)
    assert chrome_reader._authorized(POSTING, f"{SITE}/jobs/view/4100000001/?refId=x")
    for other in (
        "https://www.linkedin.com.evil.example/jobs/view/4100000001/",  # a look-alike host
        "https://evil.example/jobs/view/4100000001/",                   # a different site
        "https://careers.example-robots.example/jobs/42",               # a cross-site target
        "https://fr.linkedin.com/jobs/view/4100000001/",                # a folded country host
        "https://www.linkedin.com:8443/jobs/view/4100000001/",          # an unexpected port
        "http://www.linkedin.com/jobs/view/4100000001/",                # not https
    ):
        assert not chrome_reader._authorized(POSTING, other), other


@pytest.mark.parametrize(
    "target",
    [
        "https://www.linkedin.com.evil.example/jobs/view/4100000001/",
        "https://www.linkedin.com:8443/jobs/view/4100000001/",
        "https://careers.example-robots.example/jobs/42",
    ],
)
@pytest.mark.asyncio(loop_scope="module")
async def test_a_look_alike_host_an_odd_port_or_a_cross_site_redirect_is_refused(site, target):
    # The posting redirects the tab's document to an unauthorized address. It is refused
    # before the request leaves: nothing is read, and no request reaches that address.
    site.pages[POSTING] = (302, target)
    assert await read(site) is None
    assert [url for _method, url in site.requests] == [POSTING]
