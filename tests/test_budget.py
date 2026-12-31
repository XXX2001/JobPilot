"""The request budget of a job site, against a local server: gap, daily count, back-off."""

from __future__ import annotations

import asyncio
import random
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy import select

from backend.config import settings
from backend.database import AsyncSessionLocal
from backend.models.job import HostBudget
from backend.scraping import budget
from backend.scraping.scrapling_fetcher import ScraplingFetcher, SiteBlocked
from tests.boards_server import Board, card, search_page


class Clock:
    """The wall clock and the clock that cannot be set, both under the test's control."""

    def __init__(self, monkeypatch) -> None:
        self.now = datetime(2026, 6, 1, 9, 0, 0)
        self.mono = 1000.0
        monkeypatch.setattr(budget, "_now", lambda: self.now)
        monkeypatch.setattr(budget, "_monotonic", lambda: self.mono)

    def pass_time(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)
        self.mono += seconds


@pytest.fixture
def clock(monkeypatch):
    monkeypatch.setattr(settings, "BOARD_GAP_SECONDS", (240, 420))
    monkeypatch.setattr(settings, "BOARD_DAILY_REQUESTS", 150)
    monkeypatch.setattr(settings, "BOARD_BACKOFF_SECONDS", 3600)
    monkeypatch.setattr(settings, "BOARD_BACKOFF_MAX_SECONDS", 86400)
    return Clock(monkeypatch)


@pytest.fixture
def board():
    server = Board()
    server.pages["/search"] = (200, {}, search_page([card(1, "Robotics Engineer")]))
    server.pages["/jobs/view/1/"] = (200, {}, "<title>Job</title><p>text</p>")
    yield server
    server.close()


def fetcher() -> ScraplingFetcher:
    return ScraplingFetcher(MagicMock(generate_text=AsyncMock()))


async def row(host: str = "127.0.0.1") -> HostBudget:
    async with AsyncSessionLocal() as db:
        return (await db.execute(select(HostBudget).where(HostBudget.host == host))).scalar_one()


async def test_second_request_inside_the_gap_is_not_sent(clock, board):
    await fetcher().fetch_page(board.url + "/search")
    for seconds in (0, 100, 139):  # 239 s after the first: still inside the shortest gap
        clock.pass_time(seconds)
        with pytest.raises(budget.BudgetWait) as wait:
            await fetcher().fetch_page(board.url + "/search")
        assert wait.value.until > clock.now
    assert len(board.requests) == 1
    clock.pass_time(181)  # 420 s: past the longest gap
    await fetcher().fetch_page(board.url + "/search")
    assert len(board.requests) == 2


async def test_search_pages_and_posting_pages_share_the_gap(clock, board):
    await fetcher().fetch_page(board.url + "/search", kind="search")
    with pytest.raises(budget.BudgetWait):
        await fetcher().fetch_page(board.url + "/jobs/view/1/", kind="enrich")
    assert board.paths == ["/search"]


async def test_two_requests_at_once_send_one(clock, board):
    results = await asyncio.gather(
        fetcher().fetch_page(board.url + "/search", kind="search"),
        fetcher().fetch_page(board.url + "/jobs/view/1/", kind="enrich"),
        return_exceptions=True,
    )
    assert sum(isinstance(r, budget.BudgetWait) for r in results) == 1
    assert len(board.requests) == 1


async def test_the_gap_holds_after_a_restart(clock, board):
    await fetcher().fetch_page(board.url + "/search")
    budget._locks.clear()  # a new process has no memory: only the database row
    clock.mono = 5.0  # ... and its own monotonic clock
    clock.now += timedelta(seconds=200)
    with pytest.raises(budget.BudgetWait):
        await fetcher().fetch_page(board.url + "/search")
    assert len(board.requests) == 1


async def test_a_clock_set_forward_does_not_shorten_the_gap(clock, board):
    await fetcher().fetch_page(board.url + "/search")
    clock.now += timedelta(hours=3)  # the wall clock jumps; ten seconds really passed
    clock.mono += 10
    with pytest.raises(budget.BudgetWait) as wait:
        await fetcher().fetch_page(board.url + "/search")
    assert wait.value.until - clock.now <= timedelta(seconds=420)
    assert len(board.requests) == 1
    clock.pass_time(420)
    await fetcher().fetch_page(board.url + "/search")
    assert len(board.requests) == 2


async def test_a_clock_set_back_neither_sends_early_nor_waits_for_ever(clock, board):
    await fetcher().fetch_page(board.url + "/search")
    clock.now -= timedelta(days=30)
    clock.mono += 10
    with pytest.raises(budget.BudgetWait) as wait:
        await fetcher().fetch_page(board.url + "/search")
    # At most one wait, with the one small step that an accepted answer narrows it by.
    assert wait.value.until - clock.now <= timedelta(seconds=420 * (1 + budget.GAP_STEP))
    clock.pass_time(429)
    await fetcher().fetch_page(board.url + "/search")
    assert len(board.requests) == 2


async def test_429_with_retry_after_stops_the_site_for_that_long(clock, board):
    board.pages["/search"] = (429, {"Retry-After": "900"}, "<title>Too many requests</title>")
    with pytest.raises(SiteBlocked):
        await fetcher().fetch_page(board.url + "/search")
    stored = await row()
    assert stored.blocked_until == clock.now + timedelta(seconds=900)
    assert "429" in stored.last_note
    clock.pass_time(899)
    with pytest.raises(budget.BudgetWait) as wait:
        await fetcher().fetch_page(board.url + "/jobs/view/1/", kind="enrich")
    assert "refused" in wait.value.reason
    assert len(board.requests) == 1
    clock.pass_time(2)
    await fetcher().fetch_page(board.url + "/jobs/view/1/", kind="enrich")
    assert (await row()).block_count == 1  # a posting page says nothing about search pages
    clock.pass_time(841)  # after a refusal the wait between two requests is twice as long
    board.pages["/search"] = (200, {}, search_page([card(1, "Robotics Engineer")]))
    await fetcher().fetch_page(board.url + "/search")
    assert (await row()).block_count == 0  # an accepted search page ends the back-off


@pytest.mark.parametrize("answer", [
    (429, {}, "<title>Too many requests</title>"),
    (403, {}, "<title>Forbidden</title>"),
    (200, {}, "<title>Just a moment...</title>"),
])
async def test_a_refusal_without_retry_after_stops_the_site_an_hour_then_doubles(
    clock, board, answer
):
    board.pages["/search"] = answer
    waits = []
    for _ in range(4):
        with pytest.raises(SiteBlocked):
            await fetcher().fetch_page(board.url + "/search")
        stored = await row()
        waits.append((stored.blocked_until - clock.now).total_seconds())
        with pytest.raises(budget.BudgetWait):
            await fetcher().fetch_page(board.url + "/search")
        clock.now = stored.blocked_until + timedelta(seconds=1)
        clock.mono += waits[-1] + 1
    assert waits == [3600, 7200, 14400, 28800]
    assert len(board.requests) == 4  # one request per back-off, never a loop


async def test_back_off_has_a_ceiling_and_a_repeated_retry_after_grows(clock, board, monkeypatch):
    monkeypatch.setattr(settings, "BOARD_BACKOFF_MAX_SECONDS", 7200)
    board.pages["/search"] = (429, {"Retry-After": "60"}, "<title>Too many requests</title>")
    waits = []
    for _ in range(4):
        with pytest.raises(SiteBlocked):
            await fetcher().fetch_page(board.url + "/search")
        stored = await row()
        waits.append((stored.blocked_until - clock.now).total_seconds())
        clock.pass_time(waits[-1] + 1)
    # A short Retry-After is never shorter than the gap; a site that refuses again right
    # after it is left alone for the back-off.
    assert waits == [420, 3600, 7200, 7200]


async def test_daily_count_stops_the_site_until_tomorrow(clock, board, monkeypatch):
    monkeypatch.setattr(settings, "BOARD_DAILY_REQUESTS", 3)
    for _ in range(3):
        await fetcher().fetch_page(board.url + "/search")
        clock.pass_time(421)
    with pytest.raises(budget.BudgetWait) as wait:
        await fetcher().fetch_page(board.url + "/search")
    assert "daily" in wait.value.reason
    assert wait.value.until == datetime(2026, 6, 2)
    clock.now = datetime(2026, 6, 2, 0, 0, 1)
    await fetcher().fetch_page(board.url + "/search")
    assert len(board.requests) == 4 and (await row()).day_count == 1


async def test_a_request_without_answer_still_starts_the_gap(clock, board):
    port = board.url.rsplit(":", 1)[1]
    board.close()
    with pytest.raises(Exception) as failure:  # noqa: PT011 - whatever the client raises
        await fetcher().fetch_page(f"http://127.0.0.1:{port}/search")
    assert not isinstance(failure.value, (budget.BudgetWait, SiteBlocked))
    with pytest.raises(budget.BudgetWait):
        await fetcher().fetch_page(f"http://127.0.0.1:{port}/search")
    assert (await row()).blocked_until is None  # no answer is not a refusal


async def test_a_request_without_answer_forgives_no_refusal(clock, board):
    board.pages["/search"] = (429, {}, "<title>Too many requests</title>")
    with pytest.raises(SiteBlocked):
        await fetcher().fetch_page(board.url + "/search")
    clock.pass_time(3601)
    port = board.url.rsplit(":", 1)[1]
    board.close()  # the site now gives no answer at all
    with pytest.raises(Exception) as failure:  # noqa: PT011 - whatever the client raises
        await fetcher().fetch_page(f"http://127.0.0.1:{port}/search")
    assert not isinstance(failure.value, (budget.BudgetWait, SiteBlocked))
    assert (await row()).block_count == 1
    clock.pass_time(841)  # the wait between two requests has doubled with the refusal
    ticket = await budget.reserve(f"http://127.0.0.1:{port}/search")
    until = await budget.settle(ticket, refused=True, note="HTTP 429")
    assert (until - clock.now).total_seconds() == 7200


async def test_an_accepted_search_page_does_not_forgive_a_refused_posting_page(clock, board):
    board.pages["/jobs/view/1/"] = (429, {}, "<title>Too many requests</title>")
    with pytest.raises(SiteBlocked):
        await fetcher().fetch_page(board.url + "/jobs/view/1/", kind="enrich")
    clock.pass_time(3601)
    await fetcher().fetch_page(board.url + "/search")  # accepted
    assert (await row()).block_count == 1 and (await row()).block_kind == "enrich"
    clock.pass_time(841)  # the wait between two requests has doubled with the refusal
    with pytest.raises(SiteBlocked):
        await fetcher().fetch_page(board.url + "/jobs/view/1/", kind="enrich")
    assert ((await row()).blocked_until - clock.now).total_seconds() == 7200
    clock.pass_time(7201)
    board.pages["/jobs/view/1/"] = (200, {}, "<title>Job</title><p>text</p>")
    await fetcher().fetch_page(board.url + "/jobs/view/1/", kind="enrich")
    assert (await row()).block_count == 0 and (await row()).block_kind is None


async def test_a_clock_set_forward_does_not_end_a_refusal(clock, board):
    board.pages["/search"] = (429, {}, "<title>Too many requests</title>")
    with pytest.raises(SiteBlocked):
        await fetcher().fetch_page(board.url + "/search")
    clock.now += timedelta(hours=3)  # the wall clock jumps
    clock.mono += 421  # really seven minutes later
    with pytest.raises(budget.BudgetWait) as wait:
        await fetcher().fetch_page(board.url + "/search")
    assert "refused" in wait.value.reason and len(board.requests) == 1
    clock.pass_time(3600)
    board.pages["/search"] = (200, {}, search_page([card(1, "Robotics Engineer")]))
    await fetcher().fetch_page(board.url + "/search")


async def test_the_back_off_is_never_shorter_than_the_gap(clock, board, monkeypatch):
    monkeypatch.setattr(settings, "BOARD_BACKOFF_SECONDS", 0)
    board.pages["/search"] = (403, {}, "<title>Forbidden</title>")
    with pytest.raises(SiteBlocked):
        await fetcher().fetch_page(board.url + "/search")
    assert ((await row()).blocked_until - clock.now).total_seconds() == 420


async def test_a_redirect_to_another_site_starts_that_site_s_wait_too(clock, board):
    other = Board()
    try:
        other.pages["/landing"] = (200, {}, search_page([card(1, "Robotics Engineer")]))
        target = other.url.replace("127.0.0.1", "localhost") + "/landing"
        board.pages["/search"] = (302, {"Location": target}, "")
        await fetcher().fetch_page(board.url + "/search")
        assert other.paths == ["/landing"]
        assert (await row("localhost")).day_count == 1
        with pytest.raises(budget.BudgetWait):
            await budget.reserve(target)
    finally:
        other.close()


# ── The wait adapts to refusals ────────────────────────────────────────────────


async def test_a_refusal_doubles_the_gap_and_accepted_requests_narrow_it_again(clock, board):
    board.pages["/search"] = (429, {}, "<title>Too many requests</title>")
    with pytest.raises(SiteBlocked):
        await fetcher().fetch_page(board.url + "/search")
    assert (await row()).gap_factor == 2.0
    board.pages["/search"] = (200, {}, search_page([card(1, "Robotics Engineer")]))
    clock.pass_time(3601)
    await fetcher().fetch_page(board.url + "/search")
    # The gap is now drawn between twice 240 and twice 420 seconds.
    clock.pass_time(479)
    with pytest.raises(budget.BudgetWait) as wait:
        await fetcher().fetch_page(board.url + "/search")
    assert wait.value.kind == "gap"
    clock.pass_time(840 - 479 + 1)
    await fetcher().fetch_page(board.url + "/search")
    assert (await row()).gap_factor == pytest.approx(2.0 - 2 * budget.GAP_STEP)
    # Each accepted request takes one step off, and the factor ends at 1, not below.
    for _ in range(round(1 / budget.GAP_STEP) + 5):
        clock.pass_time(841)
        await fetcher().fetch_page(board.url + "/search")
    assert (await row()).gap_factor == 1.0
    clock.pass_time(421)  # the gap of before
    await fetcher().fetch_page(board.url + "/search")


async def test_the_widened_gap_is_at_most_an_hour_and_no_answer_changes_nothing(
    clock, board, monkeypatch
):
    monkeypatch.setattr(settings, "BOARD_GAP_SECONDS", (480, 720))
    board.pages["/search"] = (429, {}, "<title>Too many requests</title>")
    for _ in range(5):
        with pytest.raises(SiteBlocked):
            await fetcher().fetch_page(board.url + "/search")
        clock.pass_time(86401)
    assert (await row()).gap_factor == 5.0  # 3600 / 720: doubled 2, 4, then held at the cap
    ticket = await budget.reserve(board.url + "/search")
    assert 480 * 5 <= ticket.gap <= budget.MAX_ADAPTED_GAP_S
    # A request without an answer says nothing about what the site accepts.
    await budget.settle(ticket, refused=False, note="no answer", answered=False)
    assert (await row()).gap_factor == 5.0
    # A gap that is configured longer than an hour is not made shorter, and not widened.
    monkeypatch.setattr(settings, "BOARD_GAP_SECONDS", (5000, 7200))
    clock.pass_time(3601)
    assert (await budget.reserve(board.url + "/search")).gap >= 5000


async def _requests_to_a_site_like_the_measured_night(clock, hours: float) -> tuple[int, int]:
    """(accepted, refused) requests in ``hours`` to a site that accepts at most 8 requests
    in any 90 minutes. Such a site fits what was measured in the night of 2026-12-28: eight
    search pages about 10.5 minutes apart were accepted and the ninth was refused. The real
    limit is not known."""
    start, taken, accepted, refused = clock.now, [], 0, 0
    while clock.now - start < timedelta(hours=hours):
        try:
            ticket = await budget.reserve("https://board.example/jobs/search/")
        except budget.BudgetWait as wait:
            clock.pass_time(wait.seconds + 1)
            continue
        refuse = sum(clock.now - at < timedelta(minutes=90) for at in taken) >= 8
        if not refuse:
            taken.append(clock.now)
        accepted, refused = accepted + (not refuse), refused + refuse
        await budget.settle(ticket, refused=refuse, note="HTTP 429" if refuse else "HTTP 200")
    return accepted, refused


async def test_a_site_like_the_measured_night_is_refused_rarely_once_the_gap_adapts(
    clock, monkeypatch
):
    monkeypatch.setattr(settings, "BOARD_GAP_SECONDS", (480, 720))
    monkeypatch.setattr(settings, "BOARD_BACKOFF_SECONDS", 7200)
    monkeypatch.setattr(settings, "BOARD_DAILY_REQUESTS", 10_000)
    monkeypatch.setattr(budget, "_rng", random.Random(1))
    monkeypatch.setattr(budget, "GAP_GROWTH", 1.0)  # the fixed gap of before
    fixed_accepted, fixed_refused = await _requests_to_a_site_like_the_measured_night(clock, 72)
    async with AsyncSessionLocal() as db:
        await db.delete(await db.get(HostBudget, "board.example"))
        await db.commit()
    monkeypatch.setattr(budget, "GAP_GROWTH", 2.0)
    accepted, refused = await _requests_to_a_site_like_the_measured_night(clock, 72)
    # The fixed gap runs into the limit every few hours, for three days. The adapting gap
    # is refused a few times in all, and it gets more pages because it sits out fewer
    # back-offs.
    assert fixed_refused >= 15
    assert refused <= fixed_refused / 3
    assert accepted > fixed_accepted


async def test_signed_in_reads_have_their_own_gap_daily_count_and_one_day_stop(
    clock, monkeypatch
):
    monkeypatch.setattr(settings, "CHROME_READ_GAP_SECONDS", (120, 300))
    monkeypatch.setattr(settings, "CHROME_READ_DAILY", 3)
    url = "https://www.linkedin.com/jobs/view/1/"
    assert budget.signed_in_key(url) == "linkedin.com#signed-in"
    first = await budget.reserve(url, "enrich", signed_in=True)
    assert first.host == "linkedin.com#signed-in" and 120 <= first.gap <= 300
    # The signed-out budget of the same site is another row: it was not touched.
    await budget.reserve(url, "search")
    await budget.settle(first, refused=False, note="read")
    clock.pass_time(119)
    with pytest.raises(budget.BudgetWait):
        await budget.reserve(url, "enrich", signed_in=True)
    for _ in range(2):
        clock.pass_time(301)
        ticket = await budget.reserve(url, "enrich", signed_in=True)
        await budget.settle(ticket, refused=False, note="read")
    clock.pass_time(301)
    with pytest.raises(budget.BudgetWait) as wait:
        await budget.reserve(url, "enrich", signed_in=True)
    assert wait.value.kind == "daily"
    assert await budget.enriched_today() == 0  # the day's signed-out posting pages: none

    clock.now = datetime(2026, 6, 2, 0, 0, 1)
    clock.mono += 86400
    ticket = await budget.reserve(url, "enrich", signed_in=True)
    until = await budget.settle(ticket, refused=True, note="a sign-in page")
    assert until == clock.now + timedelta(hours=24)
    stored = await row("linkedin.com#signed-in")
    assert stored.gap_factor == 1.0  # this budget does not adapt: it stops
    clock.pass_time(86399)
    held = await budget.waits("linkedin.com#signed-in")
    assert held is not None and held.kind == "refused" and "a sign-in page" in held.reason
    clock.pass_time(2)
    assert await budget.waits("linkedin.com#signed-in") is None
    # A second objection is again one day, not two.
    ticket = await budget.reserve(url, "enrich", signed_in=True)
    assert await budget.settle(ticket, refused=True, note="HTTP 429") == clock.now + timedelta(
        hours=24
    )


@pytest.mark.parametrize("url, key", [
    ("https://www.linkedin.com/jobs/search/?keywords=x", "linkedin.com"),
    ("https://fr.linkedin.com/jobs/view/1", "linkedin.com"),
    ("https://uk.indeed.com/jobs", "indeed.com"),
    # The country domains of one board are one site.
    ("https://www.indeed.co.uk/jobs", "indeed.com"),
    ("https://www.google.fr/search", "google.com"),
    ("https://www.glassdoor.fr/Emploi/x.htm", "glassdoor.com"),
    ("https://jobs.example.co.uk/x", "example.co.uk"),
    ("http://127.0.0.1:8123/x", "127.0.0.1"),
])
def test_site_key(url, key):
    assert budget.site_key(url) == key


def test_retry_after_forms():
    now = datetime(2026, 6, 1, 9, 0, 0)
    assert budget.retry_after_seconds({"Retry-After": "120"}) == 120
    assert budget.retry_after_seconds({"retry-after": "Mon, 01 Jun 2026 09:10:00 GMT"}, now) == 600
    assert budget.retry_after_seconds({"Retry-After": "Mon, 01 Jun 2026 08:00:00 GMT"}, now) == 0
    assert budget.retry_after_seconds({"Retry-After": "99999999"}) == budget.MAX_RETRY_AFTER_S
    assert budget.retry_after_seconds({"Retry-After": "soon"}) is None
    assert budget.retry_after_seconds({}) is None and budget.retry_after_seconds(None) is None


# ── Fix 2: a durable site-level stop an accepted request cannot clear ─────────


async def _object(clock, url: str) -> tuple[str, "datetime"]:
    """Record a signed-in objection as the chrome reader does (``stop=True``) and return
    (the budget key, the stop time)."""
    key = budget.signed_in_key(url)
    ticket = await budget.reserve(url, "enrich", signed_in=True)
    until = await budget.settle(ticket, refused=True, note="a sign-in page", stop=True)
    assert until is not None
    return key, until


async def test_a_durable_stop_is_not_cleared_by_a_later_successful_settle(clock, monkeypatch):
    monkeypatch.setattr(settings, "CHROME_READ_GAP_SECONDS", (120, 300))
    monkeypatch.setattr(settings, "CHROME_READ_DAILY", 3)
    key, until = await _object(clock, "https://www.linkedin.com/jobs/view/1/")
    stored = await row(key)
    assert stored.stopped_until == until and stored.blocked_until == until
    # A successful settle that races in after the stop (a read reserved just before the
    # objection) must not shorten, forgive or clear it.
    stray = budget.Ticket(key, 100.0, "enrich")
    assert await budget.settle(stray, refused=False, note="read") == until
    stored = await row(key)
    assert stored.stopped_until == until  # untouched by the success
    held = await budget.waits(key)
    assert held is not None and held.kind == "refused" and "a sign-in page" in held.reason


async def test_a_durable_stop_survives_a_restart(clock, monkeypatch):
    monkeypatch.setattr(settings, "CHROME_READ_GAP_SECONDS", (120, 300))
    key, until = await _object(clock, "https://www.linkedin.com/jobs/view/2/")
    budget._locks.clear()  # a new process keeps nothing in memory: only the database row
    held = await budget.waits(key)
    assert held is not None and held.kind == "refused" and held.until == until
    clock.pass_time(budget.SIGNED_IN_STOP_S - 1)  # still inside the stop
    with pytest.raises(budget.BudgetWait) as wait:
        await budget.reserve("https://www.linkedin.com/jobs/view/2/", "enrich", signed_in=True)
    assert wait.value.kind == "refused"
    clock.pass_time(2)  # past the mandatory wait: the stop ends on its own
    assert await budget.waits(key) is None


async def test_only_an_explicit_resume_clears_a_durable_stop(clock, monkeypatch):
    monkeypatch.setattr(settings, "CHROME_READ_GAP_SECONDS", (120, 300))
    key, _until = await _object(clock, "https://www.linkedin.com/jobs/view/3/")
    assert await budget.waits(key) is not None
    await budget.resume(key)
    assert await budget.waits(key) is None
    assert (await row(key)).stopped_until is None
    # The site can be read again at once: the leftover gap was dropped with the stop.
    again = await budget.reserve("https://www.linkedin.com/jobs/view/3/", "enrich", signed_in=True)
    assert again.host == key
