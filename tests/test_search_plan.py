"""The paced board search, end to end against a local server: plan, pace, rank, descriptions."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from urllib.parse import quote_plus, urlsplit

import pytest
from sqlalchemy import select
from sqlalchemy.exc import OperationalError

from backend.applier import autopilot
from backend.config import settings
from backend.database import AsyncSessionLocal
from backend.models.assist import AutopilotSetting
from backend.models.job import HostBudget, Job, JobMatch, JobSource, SearchPlanItem
from backend.models.user import SearchSettings
from backend.monitor import shortlist
from backend.scraping import boards, budget, chrome_reader, plan, site_map
from backend.scraping.boards import MemberPosting
from backend.scraping.plan import PacedSearch
from backend.scraping.scrapling_fetcher import ScraplingFetcher
from tests.boards_server import Board, card, posting_page, search_page
from tests.test_budget import Clock

POSTING = (
    "We build collaborative robot arms. You write motion planning and control software in "
    "C++ and Python with ROS, test it on real robots and review code. Requirements: a degree "
    "in robotics, three years of experience with ROS and C++, fluent English."
)


class LocalFetcher(ScraplingFetcher):
    """The real fetcher, with search addresses on the local server."""

    def __init__(self, base: str, llm) -> None:
        super().__init__(llm)
        self.base = base

    def _build_search_url(self, base_url, site, keywords, location="", country_code="",
                          max_age_days=None, page=1):
        return (f"{self.base}/jobs/search/?keywords={quote_plus(' '.join(keywords))}"
                f"&location={quote_plus(location)}&page={page}")


@pytest.fixture
def clock(monkeypatch):
    monkeypatch.setattr(settings, "BOARD_GAP_SECONDS", (240, 420))
    monkeypatch.setattr(settings, "BOARD_DAILY_REQUESTS", 150)
    monkeypatch.setattr(settings, "BOARD_BACKOFF_SECONDS", 3600)
    monkeypatch.setattr(settings, "ENRICH_DAILY_MAX", 50)
    monkeypatch.setattr(settings, "SEARCH_REPEAT_HOURS", 0)
    clock = Clock(monkeypatch)
    monkeypatch.setattr(plan, "naive_utc_now", lambda: clock.now)
    monkeypatch.setattr(autopilot, "naive_utc_now", lambda: clock.now)
    return clock


@pytest.fixture
def searches_only(monkeypatch, clock):
    """No posting page is read: the test is about the searches."""
    monkeypatch.setattr(settings, "ENRICH_DAILY_MAX", 0)


@pytest.fixture
def board(monkeypatch):
    server = Board()
    server.sent_at = []
    # Posting links and their site point at the local server instead of the real board.
    monkeypatch.setattr(boards, "LINKEDIN_POSTING", server.url + "/jobs/view/{}/")
    monkeypatch.setitem(boards._SITES, "127.0.0.1", "linkedin")
    monkeypatch.setattr(plan, "sanitize_url", lambda url: url)
    yield server
    server.close()


def titles_page(titles: list[str], first_id: int = 1):
    """A search page whose cards differ per keyword and place, so that every search is new."""
    def page(query, _path):
        key = f"{query.get('keywords', [''])[0]}|{query.get('location', [''])[0]}"
        base = first_id + (abs(hash(key)) % 9000) * 100
        return 200, {}, search_page([
            card(base + i, title, company=f"Co {key} {i}") for i, title in enumerate(titles)
        ])
    return page


async def setup(keywords, places=("Paris",), criteria=None, daily_limit=10, **source_config) -> int:
    async with AsyncSessionLocal() as db:
        db.add(SearchSettings(
            id=1, keywords={"include": list(keywords)}, locations={"items": list(places)},
            min_match_score=30.0, criteria=criteria, daily_limit=daily_limit,
        ))
        source = (await db.scalars(select(JobSource).where(JobSource.name == "linkedin"))).first()
        if source is None:  # the app seeds the default boards at start-up
            source = JobSource(name="linkedin", type="browser", enabled=True,
                               url="https://www.linkedin.com/jobs/")
            db.add(source)
        source.config = source_config or {}
        for other in (await db.scalars(select(JobSource).where(JobSource.name != "linkedin"))):
            other.enabled = False
        await db.commit()
        return source.id


def search(board, llm=None, chrome=None) -> PacedSearch:
    llm = llm or MagicMock(generate_text=AsyncMock(return_value=""))
    return PacedSearch(LocalFetcher(board.url, llm), chrome=chrome and chrome.reader)


async def items() -> list[SearchPlanItem]:
    async with AsyncSessionLocal() as db:
        return list((await db.scalars(select(SearchPlanItem).order_by(SearchPlanItem.id))).all())


async def matches() -> list[tuple[JobMatch, Job]]:
    async with AsyncSessionLocal() as db:
        return [tuple(r) for r in (await db.execute(
            select(JobMatch, Job).join(Job, Job.id == JobMatch.job_id).order_by(JobMatch.id)
        )).all()]


KEYWORDS = [f"robotics engineer {n}" for n in range(12)]


async def test_refresh_plans_every_keyword_and_place_and_sends_nothing(clock, board):
    await setup(KEYWORDS, ("Paris", "Lyon"))
    paced = search(board)
    status = await paced.top_up()
    assert status.waiting == 24 and status.done == 0
    assert board.requests == []
    assert {(i.keyword, i.location) for i in await items()} == {
        (k, p) for k in KEYWORDS for p in ("Paris", "Lyon")
    }
    assert status.text.startswith(
        "LinkedIn allows few requests: 0 of 24 searches done, next within a minute")


async def test_a_second_refresh_during_a_cycle_adds_no_request(searches_only, clock, board):
    await setup(["robotics engineer", "ros developer"], ("Paris", "Lyon"))
    board.pages["/jobs/search/"] = titles_page(["Robotics Engineer"])
    paced = search(board)
    await paced.top_up()
    await paced.tick()
    assert len(board.requests) == 1
    status = await paced.top_up()
    assert status.waiting == 3 and status.done == 1 and len(await items()) == 4
    assert "LinkedIn allows few requests: 1 of 4 searches done, next at " in status.text
    assert "; 1 job found, 1 new match" in status.text
    await paced.tick()  # and no request before the gap has passed
    assert len(board.requests) == 1


async def test_every_keyword_and_place_is_reached_one_request_per_gap(searches_only, clock, board):
    keywords = ["robotics engineer", "ros developer", "control engineer"]
    await setup(keywords, ("Paris", "Lyon"))
    times = []

    def page(query, path):
        times.append(clock.now)
        return titles_page(["Robotics Engineer", "ROS Developer"])(query, path)

    board.pages["/jobs/search/"] = page
    paced = search(board)
    await paced.top_up()
    for _ in range(6):
        await paced.tick()
        await paced.tick()  # a second tick inside the gap sends nothing
        clock.pass_time(100)
        await paced.tick()  # still inside
        clock.pass_time(321)
    assert len(board.requests) == 6
    assert len(set(board.paths)) == 6  # each keyword x place exactly once
    assert all((b - a).total_seconds() >= 240 for a, b in zip(times, times[1:]))
    assert not any(i.pending for i in await items())
    status = await paced.status()
    assert status.done == 6 and status.waiting == 0 and status.found == 12

    # The next cycle starts with the search that was fetched longest ago.
    first = board.paths[0]
    await paced.top_up()
    await paced.tick()
    assert board.paths[6] == first


async def test_the_plan_goes_on_where_it_stopped_after_a_restart(searches_only, clock, board):
    await setup(["robotics engineer", "ros developer", "control engineer"], ("Paris",))
    board.pages["/jobs/search/"] = titles_page(["Robotics Engineer"])
    paced = search(board)
    await paced.top_up()
    await paced.tick()
    clock.pass_time(421)
    budget._locks.clear()
    restarted = search(board)  # a new process: only the database knows the plan
    await restarted.tick()
    await restarted.tick()
    clock.pass_time(421)
    await restarted.tick()
    assert len(board.requests) == 3 and len(set(board.paths)) == 3


async def test_cards_become_ranked_matches_without_a_model(clock, board):
    await setup(["robotics engineer"], ("Paris",))
    board.pages["/jobs/search/"] = (200, {}, search_page([
        card(11, "Robotics Technician"),
        card(12, "Robotics Engineer", place="Paris, France"),
        card(13, "Sales Manager"),
        card(14, "Senior Robotics Engineer", company="Other Co", place="Paris, France"),
    ]))
    llm = MagicMock(generate_text=AsyncMock())
    paced = search(board, llm)
    await paced.top_up()
    await paced.tick()
    llm.generate_text.assert_not_awaited()
    stored = await matches()
    by_title = {job.title: match for match, job in stored}
    # The board's own search found it, so it is kept: the title gate judges it, not the score.
    assert by_title.pop("Sales Manager").score == 0
    assert set(by_title) == {"Robotics Technician", "Robotics Engineer", "Senior Robotics Engineer"}
    assert all(m.provisional and m.score == 50.0 for m in by_title.values())  # flat scores
    ranks = {title: m.pre_score for title, m in by_title.items()}
    assert ranks["Robotics Engineer"] >= ranks["Senior Robotics Engineer"] > ranks[
        "Robotics Technician"] > 0
    job = next(job for _m, job in stored if job.title == "Robotics Engineer")
    assert job.external_id == "li-12" and job.source_id is not None
    assert "4 jobs found, 4 new matches" in paced.last_status.message


async def test_descriptions_are_read_best_rank_first_then_scored_and_judged(
    clock, board, monkeypatch
):
    await setup(["robotics engineer"], ("Paris",), criteria={"levels": ["confirmed"]})
    board.pages["/jobs/search/"] = (200, {}, search_page([
        card(21, "Robotics Technician"),
        card(22, "Robotics Engineer", place="Paris, France"),
    ]))
    board.pages["/jobs/view/22/"] = (200, {}, posting_page(POSTING))
    board.pages["/jobs/view/21/"] = (200, {}, posting_page(POSTING + " Technician role."))
    llm = MagicMock(generate_text=AsyncMock())
    paced = search(board, llm)
    await paced.top_up()
    await paced.tick()
    clock.pass_time(421)
    await paced.tick()
    assert board.paths[1] == "/jobs/view/22/"  # the best title rank first
    by_title = {job.title: (match, job) for match, job in await matches()}
    match, job = by_title["Robotics Engineer"]
    assert job.description.startswith("We build collaborative robot arms")
    assert not match.provisional and match.enrich_tries == 1  # scored on the text now
    assert by_title["Robotics Technician"][0].provisional
    llm.generate_text.assert_not_awaited()

    # The shortlist judges the match that has a text; the other one stays title-only.
    answer = {"quote": "three years of experience with ROS and C++", "missing": [],
              "reason": "Fits.", "skip_because": "none", "decision": "apply"}
    model = MagicMock(complete_json=AsyncMock(return_value=answer), model="fake")
    monkeypatch.setattr(shortlist, "_models", AsyncMock(return_value=[model]))
    monkeypatch.setattr(shortlist, "notify_new_match", AsyncMock())
    monkeypatch.setattr(shortlist.title_gate, "run", AsyncMock(return_value=0))  # own tests
    await shortlist.shortlist_tick()
    by_title = {job.title: match for match, job in await matches()}
    assert by_title["Robotics Engineer"].triage == "apply"
    assert by_title["Robotics Technician"].triage == "title_only"
    model.complete_json.assert_awaited_once()

    clock.pass_time(421)
    await paced.tick()
    assert board.paths[2] == "/jobs/view/21/"
    await shortlist.shortlist_tick()
    assert {job.title: m.triage for m, job in await matches()}["Robotics Technician"] == "apply"


async def test_searches_and_descriptions_take_turns_on_one_site(clock, board):
    await setup(["robotics engineer", "ros developer", "control engineer"], ("Paris",))
    board.pages["/jobs/search/"] = titles_page(["Robotics Engineer", "ROS Developer"])
    board.default = (200, {}, posting_page(POSTING))
    paced = search(board)
    await paced.top_up()
    for _ in range(6):
        await paced.tick()
        clock.pass_time(421)
    kinds = ["search" if "/jobs/search/" in path else "read" for path in board.paths]
    assert kinds == ["search", "read", "search", "read", "search", "read"]
    assert (await paced.status()).read_today == 3


async def test_a_refusal_stops_the_site_and_no_search_is_lost(searches_only, clock, board):
    await setup(["robotics engineer", "ros developer", "control engineer"], ("Paris",))
    board.pages["/jobs/search/"] = (429, {}, "<title>Too many requests</title>")
    paced = search(board)
    await paced.top_up()
    await paced.tick()
    refused = board.paths[0]
    assert len(board.requests) == 1
    assert [i.pending for i in await items()] == [True, True, True]
    for _ in range(8):  # 56 minutes of ticks: the site is left alone
        clock.pass_time(421)
        await paced.tick()
    assert len(board.requests) == 1
    status = await paced.status()
    assert status.waiting == 3 and "refused a request (HTTP 429)" in status.text
    assert status.next_at == clock.now + timedelta(seconds=3600 - 8 * 421)

    board.pages["/jobs/search/"] = titles_page(["Robotics Engineer"])
    for _ in range(4):
        clock.pass_time(841)  # after the refusal the site is asked half as often
        await paced.tick()
    # The refused search went behind the others and was fetched too.
    assert len(set(board.paths)) == 3 and board.paths[-1] == refused
    assert not any(i.pending for i in await items())


WALL = (
    "<html><head><title>Sign Up | LinkedIn</title></head><body><main><h1>Join LinkedIn</h1>"
    "<form action='/uas/login-submit'><input name='session_password' type='password'>"
    "<button>Sign in</button></form></main></body></html>"
)


async def budget_row() -> HostBudget:
    async with AsyncSessionLocal() as db:
        return (await db.scalars(select(HostBudget).where(HostBudget.host == "127.0.0.1"))).one()


async def test_refused_posting_pages_slow_no_search_use_no_try_and_wait_longer_each_time(
    clock, board
):
    await setup(["robotics engineer", "ros developer", "control engineer"], ("Paris",))
    board.pages["/jobs/search/"] = titles_page(["Robotics Engineer", "ROS Developer"])
    board.default = (429, {}, "<title>Too many requests</title>")  # every posting page
    paced = search(board)
    await paced.top_up()
    for _ in range(2):  # a search, then a posting page: refused
        await paced.tick()
        clock.pass_time(421)
    assert "/jobs/view/" in board.paths[-1]
    assert ((await budget_row()).blocked_until - clock.now).total_seconds() == 3600 - 421
    status = await paced.status()
    assert "refused a request (HTTP 429)" in status.text and status.to_read > 0
    clock.pass_time(3600)
    for _ in range(2):  # the two other searches go first, one per gap, now twice as long
        await paced.tick()
        clock.pass_time(841)
    assert sum("/jobs/search/" in path for path in board.paths) == 3
    assert not any(i.pending for i in await items())
    await paced.tick()  # then a posting page again: refused, and the wait has doubled
    assert sum("/jobs/view/" in path for path in board.paths) == 2
    assert ((await budget_row()).blocked_until - clock.now).total_seconds() == 7200
    assert {m.enrich_tries for m, _job in await matches()} == {0}  # a refusal is not a try

    board.default = (200, {}, posting_page(POSTING))  # the site accepts again
    clock.pass_time(7201)
    await paced.tick()
    assert sum(bool(job.description) for _m, job in await matches()) == 1
    assert (await budget_row()).block_count == 0


async def test_a_sign_in_page_with_http_200_is_a_refusal_not_an_empty_search(
    searches_only, clock, board
):
    await setup(["robotics engineer", "ros developer"], ("Paris",))
    board.pages["/jobs/search/"] = (200, {}, WALL)
    llm = MagicMock(generate_text=AsyncMock(return_value="[]"))
    paced = search(board, llm)
    await paced.top_up()
    for _ in range(4):
        await paced.tick()
        clock.pass_time(421)
    assert len(board.requests) == 1 and llm.generate_text.await_count == 0
    status = await paced.status()
    assert status.waiting == 2 and status.done == 0
    assert "refused a request (a sign-in page)" in status.text


async def test_a_page_nobody_could_read_is_failed_not_done(searches_only, clock, board):
    await setup(["robotics engineer", "ros developer"], ("Paris",))
    board.pages["/jobs/search/"] = (200, {}, "<html><title>Jobs</title><p>a new layout</p></html>")
    paced = search(board, MagicMock(generate_text=AsyncMock(return_value="[]")))
    await paced.top_up()
    for _ in range(3):
        await paced.tick()
        clock.pass_time(421)
    status = await paced.status()
    assert (status.done, status.failed, status.waiting) == (0, 2, 0)
    assert "0 of 2 searches done, 2 failed" in status.text
    # The next scan asks for them again.
    assert (await paced.top_up()).waiting == 2


async def test_a_board_switched_off_does_not_stop_the_automatic_restart(
    searches_only, clock, board, monkeypatch
):
    await setup(["robotics engineer"], ("Paris",))
    async with AsyncSessionLocal() as db:
        other = (await db.scalars(select(JobSource).where(JobSource.name == "indeed"))).first()
        if other is None:
            other = JobSource(name="indeed", type="browser", url="https://fr.indeed.com")
            db.add(other)
        other.enabled = True
        await db.commit()
        other_id = other.id
    board.pages["/jobs/search/"] = titles_page(["Robotics Engineer"])
    paced = search(board)
    assert (await paced.top_up()).waiting == 2
    async with AsyncSessionLocal() as db:  # the owner switches the second board off
        (await db.get(JobSource, other_id)).enabled = False
        await db.commit()
    monkeypatch.setattr(settings, "SEARCH_REPEAT_HOURS", 6)
    await paced.tick()
    assert len(board.requests) == 1
    clock.pass_time(6 * 3600 + 1)
    await paced.tick()
    assert len(board.requests) == 2


async def test_two_refreshes_at_once_plan_every_search_once(clock, board):
    await setup(KEYWORDS, ("Paris", "Lyon"))
    one, two = search(board), search(board)
    results = await asyncio.gather(one.top_up(), one.top_up(), two.top_up())
    assert [r.waiting for r in results] == [24, 24, 24] and len(await items()) == 24


async def test_a_site_that_keeps_refusing_is_asked_ever_more_rarely(clock, board):
    await setup(["robotics engineer"], ("Paris",))
    board.pages["/jobs/search/"] = (403, {}, "<title>Forbidden</title>")
    paced = search(board)
    await paced.top_up()
    for _ in range(100):  # 100 ticks, 10 minutes apart: almost 17 hours
        await paced.tick()
        clock.pass_time(600)
    # Back-off of 1, 2, 4, 8 hours: five requests, not a hundred.
    assert len(board.requests) == 5


async def test_a_posting_without_text_stays_title_only_and_is_not_asked_for_ever(
    clock, board, monkeypatch
):
    await setup(["robotics engineer"], ("Paris",), criteria={"levels": ["confirmed"]})
    board.pages["/jobs/search/"] = (200, {}, search_page([card(31, "Robotics Engineer")]))
    board.pages["/jobs/view/31/"] = (200, {}, "<title>Job</title><p>Sign in to see more.</p>")
    llm = MagicMock(generate_text=AsyncMock(return_value=""))
    paced = search(board, llm)
    await paced.top_up()
    for _ in range(60):  # more than the six hours between two attempts, several times
        await paced.tick()
        clock.pass_time(1800)
    assert board.paths.count("/jobs/view/31/") == plan.ENRICH_TRIES == 2
    assert llm.generate_text.await_count == 2  # the model was the fallback, and found nothing
    monkeypatch.setattr(shortlist, "_models", AsyncMock(return_value=[]))
    await shortlist.shortlist_tick()
    (match, job), = await matches()
    assert match.triage == "title_only" and not job.description


async def test_descriptions_have_a_daily_cap(clock, board, monkeypatch):
    monkeypatch.setattr(settings, "ENRICH_DAILY_MAX", 1)
    await setup(["robotics engineer"], ("Paris",))
    board.pages["/jobs/search/"] = (200, {}, search_page([
        card(41, "Robotics Engineer"), card(42, "Robotics Engineer II", company="Two"),
    ]))
    board.default = (200, {}, posting_page(POSTING))
    paced = search(board)
    await paced.top_up()
    for _ in range(5):
        await paced.tick()
        clock.pass_time(421)
    assert len(board.requests) == 2  # one search, one description
    status = await paced.status()
    assert status.read_today == 1 and status.to_read == 1


async def test_a_title_that_breaks_a_criterion_gets_no_description(clock, board):
    await setup(["robotics engineer"], ("Paris",),
                criteria={"technician_ok": False, "contracts": ["CDI"]})
    board.pages["/jobs/search/"] = (200, {}, search_page([
        card(61, "Robotics Technician"),
        card(62, "Robotics Engineer - Internship", company="Two"),
        card(63, "Robotics Engineer", company="Three"),
    ]))
    board.default = (200, {}, posting_page(POSTING))
    paced = search(board)
    await paced.top_up()
    for _ in range(6):
        await paced.tick()
        clock.pass_time(421)
    assert [path for path in board.paths if "/jobs/view/" in path] == ["/jobs/view/63/"]
    assert len(await matches()) == 3  # the others keep their match, title-only
    assert (await paced.status()).to_read == 0


async def test_no_description_is_read_while_enough_actionable_demand_waits(clock, board):
    # Fix 1: reading is throttled by the demand the prepare queue can act on (``apply``), not
    # by described jobs the owner never applies to.
    from backend.monitor.shortlist import criteria_hash

    await setup(["robotics engineer"], ("Paris",), daily_limit=1)  # actionable_enough = 3
    board.pages["/jobs/search/"] = (200, {}, search_page([
        card(70 + n, f"Robotics Engineer {n}", company=f"Co {n}") for n in range(5)
    ]))
    board.pages.update({
        f"/jobs/view/{70 + n}/": (200, {}, posting_page(f"{POSTING} Team {n}.")) for n in range(5)
    })
    # Three jobs the prepare queue can act on already wait: that is enough actionable demand.
    digest = criteria_hash({})
    async with AsyncSessionLocal() as db:
        for n in range(3):
            job = Job(title=f"Ready {n}", company="Co", url=f"https://ready.example/{n}",
                      description=POSTING, apply_method="manual", dedup_hash=f"ready-{n}")
            db.add(job)
            await db.flush()
            db.add(JobMatch(job_id=job.id, score=90.0, status="new", triage="apply",
                            criteria_hash=digest))
        await db.commit()
    paced = search(board)
    await paced.top_up()
    for _ in range(8):
        await paced.tick()
        clock.pass_time(421)
    # No posting page of the five title-only jobs is read: the demand is already met.
    assert [path for path in board.paths if "/jobs/view/" in path] == []
    status = await paced.status()
    assert status.to_read == 5 and "jobs are ready to apply" in status.text
    # The owner acts on the ready jobs (they leave the actionable count): reading resumes.
    async with AsyncSessionLocal() as db:
        for match in (await db.scalars(select(JobMatch).where(JobMatch.triage == "apply"))).all():
            match.status = "applied"
        await db.commit()
    await paced.tick()
    assert len([path for path in board.paths if "/jobs/view/" in path]) == 1


async def test_the_model_reads_a_search_page_the_code_does_not_know(clock, board):
    await setup(["robotics engineer"], ("Paris",))
    board.pages["/jobs/search/"] = (
        200, {}, "<html><title>Jobs</title><body><p>Robotics Engineer at Forge</p></body></html>")
    llm = MagicMock(generate_text=AsyncMock(return_value=(
        '[{"title": "Robotics Engineer", "company": "Forge", "location": "Paris",'
        ' "apply_url": "https://example.com/jobs/7"}]')))
    paced = search(board, llm)
    await paced.top_up()
    await paced.tick()
    llm.generate_text.assert_awaited_once()
    assert [job.title for _m, job in await matches()] == ["Robotics Engineer"]


async def test_a_dropped_keyword_leaves_the_plan_and_a_disabled_board_is_not_asked(clock, board):
    source_id = await setup(["robotics engineer", "ros developer"], ("Paris",))
    board.pages["/jobs/search/"] = titles_page(["Robotics Engineer"])
    paced = search(board)
    await paced.top_up()
    async with AsyncSessionLocal() as db:
        (await db.get(SearchSettings, 1)).keywords = {"include": ["ros developer"]}
        await db.commit()
    await paced.top_up()
    assert [i.keyword for i in await items()] == ["ros developer"]
    async with AsyncSessionLocal() as db:
        (await db.get(JobSource, source_id)).enabled = False
        await db.commit()
    await paced.tick()
    assert board.requests == []
    assert (await paced.top_up()).total == 0


async def test_further_pages_come_after_every_first_page(searches_only, clock, board, monkeypatch):
    monkeypatch.setitem(boards.PAGE_SIZE, "linkedin", 2)
    await setup(["robotics engineer", "ros developer"], ("Paris",), max_pages=2)

    def page(query, path):
        number = int(query["page"][0])
        status, headers, body = titles_page(
            ["Robotics Engineer", "ROS Developer"], first_id=number)(query, path)
        return status, headers, body

    board.pages["/jobs/search/"] = page
    paced = search(board)
    await paced.top_up()
    for _ in range(6):
        await paced.tick()
        clock.pass_time(421)
    pages = [path.rsplit("page=", 1)[1] for path in board.paths]
    assert pages == ["1", "1", "2", "2"]  # and no third page: max_pages


async def test_the_plan_starts_again_by_itself_only_when_asked_to(
    searches_only, clock, board, monkeypatch
):
    await setup(["robotics engineer"], ("Paris",))
    board.pages["/jobs/search/"] = titles_page(["Robotics Engineer"])
    paced = search(board)
    await paced.top_up()
    await paced.tick()
    clock.pass_time(7 * 3600)
    await paced.tick()
    assert len(board.requests) == 1  # SEARCH_REPEAT_HOURS = 0: only on request
    monkeypatch.setattr(settings, "SEARCH_REPEAT_HOURS", 6)
    await paced.tick()
    await paced.tick()
    assert len(board.requests) == 2


async def test_off_ends_a_search_that_was_asked_for_before_it(searches_only, clock, board):
    """Also the next page of a search that is being read at that moment; and what the owner
    asks for at Off ends after a day."""
    await setup(["robotics engineer"], ("Paris",), max_pages=3)
    paced = search(board)
    await paced.top_up()
    item = (await items())[0]
    clock.pass_time(60)
    async with AsyncSessionLocal() as db:
        db.add(AutopilotSetting(id=1, enabled=False, stage="off", stage_since=clock.now))
        await db.commit()
        clock.pass_time(60)
        await paced._mark(item.id, found=25, new=25, next_page=True)
        assert len(await items()) == 2 and await autopilot.asleep(db)
        await paced.top_up()
        assert not await autopilot.asleep(db)
        for found in await items():
            await paced._mark(found.id, found=0, new=0)
        assert not await autopilot.asleep(db)
        clock.pass_time(25 * 3600)
        assert await autopilot.asleep(db)


async def test_find_starts_the_first_search_by_itself(searches_only, clock, board):
    await setup(["robotics engineer"], ("Paris",))
    board.pages["/jobs/search/"] = titles_page(["Robotics Engineer"])
    paced = search(board)
    await paced.tick()
    assert board.requests == []  # No level chosen and no repeat set: only on request.
    async with AsyncSessionLocal() as db:
        db.add(AutopilotSetting(id=1, enabled=False, stage="find"))
        await db.commit()
    await paced.tick()
    assert len(board.requests) == 1


async def test_a_board_that_keeps_refusing_does_not_stop_the_repeat_of_the_others(
    searches_only, clock, board
):
    source = await setup(["robotics engineer"], ("Paris",))
    board.pages["/jobs/search/"] = titles_page(["Robotics Engineer"])
    paced = search(board)
    await paced.top_up()
    await paced.tick()
    async with AsyncSessionLocal() as db:
        other = (await db.scalars(select(JobSource).where(JobSource.name == "indeed"))).first()
        if other is None:
            other = JobSource(name="indeed", type="browser", url="https://www.indeed.com/")
            db.add(other)
        other.enabled = True
        await db.flush()
        db.add(SearchPlanItem(source_id=other.id, keyword="robotics engineer", location="Paris",
                              page=1, pending=True, requested_at=clock.now, fail_count=3))
        db.add(AutopilotSetting(id=1, enabled=False, stage="find"))
        await db.commit()
    clock.pass_time(23 * 3600)
    await paced._repeat_if_due()
    assert not any(i.pending for i in await items() if i.source_id == source)
    clock.pass_time(2 * 3600)
    await paced._repeat_if_due()
    assert all(i.pending for i in await items() if i.source_id == source)


async def test_switching_off_stops_the_ticks_until_the_owner_asks_again(
    searches_only, clock, board
):
    await setup(["robotics engineer"], ("Paris",))
    board.pages["/jobs/search/"] = titles_page(["Robotics Engineer"])
    paced = search(board)
    await paced.top_up()
    await paced.tick()
    assert len(board.requests) == 1
    async with AsyncSessionLocal() as db:
        db.add(AutopilotSetting(id=1, enabled=False, stage="off", stage_since=clock.now))
        await db.commit()
    clock.pass_time(421)
    await paced.tick()
    assert len(board.requests) == 1
    clock.pass_time(421)
    await paced.top_up()
    await paced.tick()
    assert len(board.requests) == 2


async def test_enrich_route_shares_the_budget(clock, board, test_app):
    await setup(["robotics engineer"], ("Paris",))
    board.pages["/jobs/search/"] = (200, {}, search_page([card(51, "Robotics Engineer")]))
    board.pages["/jobs/view/51/"] = (200, {}, posting_page(POSTING))
    paced = search(board)
    test_app.app.state.search_plan = paced
    await paced.top_up()
    await paced.tick()
    (match, _job), = await matches()
    import backend.api.queue as queue

    queue.sanitize_url, original = (lambda url: url), queue.sanitize_url
    try:
        waiting = test_app.post(f"/api/queue/{match.id}/enrich-description")
        assert waiting.status_code == 429 and int(waiting.headers["retry-after"]) >= 240
        assert len(board.requests) == 1
        clock.pass_time(421)
        done = test_app.post(f"/api/queue/{match.id}/enrich-description")
    finally:
        queue.sanitize_url = original
    assert done.status_code == 200 and done.json()["status"] == "enriched"
    assert board.paths[-1] == "/jobs/view/51/"
    (match, _job), = await matches()
    assert not match.provisional


# ── Posting pages in the signed-in JobPilot Chrome ────────────────────────────


@pytest.fixture
def chrome(monkeypatch, clock, board):
    """The signed-in JobPilot Chrome, replaced. ``pages`` maps the path of a posting to what
    a read of it gives: a posting, None or an exception. ``opened`` lists the reads."""
    from backend.browser import choices, sessions
    from backend.browser import chrome as jobpilot_chrome

    state = SimpleNamespace(
        opened=[], pages={}, default=MemberPosting(POSTING, "external"),
        running=True, session="signed_in", attached=0,
        app=SimpleNamespace(state=SimpleNamespace(apply_engine=SimpleNamespace(busy=False))),
    )
    choices.remember_sites(["linkedin"])  # the owner's choice in ./jobpilot or Settings
    monkeypatch.setattr(settings, "CHROME_READ_GAP_SECONDS", (120, 300))
    monkeypatch.setattr(settings, "CHROME_READ_DAILY", 150)
    monkeypatch.setattr(
        jobpilot_chrome, "running_endpoint", lambda: {"port": 1} if state.running else None
    )
    monkeypatch.setattr(sessions, "session_state", AsyncMock(side_effect=lambda *_: state.session))
    monkeypatch.setattr(sessions, "note_state", AsyncMock())

    async def read_page(context, url, site, seen=None):
        path = urlsplit(url).path
        state.opened.append(path)
        answer = state.pages.get(path, state.default)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(chrome_reader, "read_page", read_page)

    @asynccontextmanager
    async def open_chrome():
        state.attached += 1
        yield object() if state.running else None

    state.reader = chrome_reader.ChromePostings(state.app, open_chrome)
    return state


def kinds(board) -> list[str]:
    return ["search" if "/jobs/search/" in path else "posting" for path in board.paths]


async def test_postings_are_read_in_the_chrome_and_signed_out_requests_are_searches_only(
    clock, board, chrome
):
    await setup(["robotics engineer", "ros developer", "control engineer"], ("Paris",))
    board.pages["/jobs/search/"] = titles_page(
        ["Robotics Engineer", "ROS Developer", "Robotics Software Engineer"]
    )
    board.default = (429, {}, "<title>Too many requests</title>")  # every signed-out posting
    paced = search(board, chrome=chrome)
    await paced.top_up()
    for _ in range(6):
        await paced.tick()
        clock.pass_time(421)
    # The site saw three search pages and no posting page without the sign-in.
    assert kinds(board) == ["search"] * 3
    assert len(chrome.opened) == 5 and len(set(chrome.opened)) == 5  # one per tick after the first
    read = [(m, job) for m, job in await matches() if job.description]
    assert len(read) == 5
    assert all(job.description == POSTING and job.apply_method == "external" for _m, job in read)
    assert all(not m.provisional and m.enrich_tries == 1 for m, _job in read)
    status = await paced.status()
    assert status.read_today == 5 and (await budget.enriched_today()) == 0
    assert "LinkedIn postings are read in the JobPilot Chrome" in status.text
    assert (await budget_row()).block_count == 0  # nothing was refused


async def test_the_signed_in_reads_keep_their_own_pace_and_daily_number(
    clock, board, chrome, monkeypatch
):
    monkeypatch.setattr(settings, "CHROME_READ_GAP_SECONDS", (120, 120))
    monkeypatch.setattr(settings, "CHROME_READ_DAILY", 4)
    await setup(["robotics engineer"], ("Paris",))
    board.pages["/jobs/search/"] = (200, {}, search_page([
        card(40 + n, f"Robotics Engineer {n}", company=f"Co {n}") for n in range(8)
    ]))
    paced = search(board, chrome=chrome)
    await paced.top_up()
    await paced.tick()  # the search; nothing to read yet
    for _ in range(10):  # five minutes of ticks, 30 seconds apart
        clock.pass_time(30)
        await paced.tick()
    assert len(chrome.opened) == 3  # one read per 120 seconds, not one per tick
    assert "postings are read in the JobPilot Chrome, next at" in (await paced.status()).text
    for _ in range(5):
        clock.pass_time(301)
        await paced.tick()
    assert len(chrome.opened) == 4  # the day's number
    status = await paced.status()
    assert "the day's 4 are used" in status.text
    assert kinds(board) == ["search"]  # and no posting page is asked for signed out instead


async def test_an_objection_stops_the_signed_in_reads_for_a_day_and_the_owner_sees_it(
    clock, board, chrome
):
    await setup(["robotics engineer"], ("Paris",))
    board.pages["/jobs/search/"] = (200, {}, search_page([
        card(50 + n, f"Robotics Engineer {n}", company=f"Co {n}") for n in range(4)
    ]))
    board.default = (200, {}, posting_page(POSTING))
    chrome.default = chrome_reader.Objection("a sign-in page")
    paced = search(board, chrome=chrome)
    await paced.top_up()
    await paced.tick()
    clock.pass_time(421)
    await paced.tick()
    assert len(chrome.opened) == 1
    stopped = await budget.waits("127.0.0.1#signed-in")
    assert stopped.kind == "refused" and stopped.until == clock.now + timedelta(hours=24)
    said = "LinkedIn showed a sign-in page in the JobPilot Chrome: no posting is read there before"
    assert said in (await paced.status()).text and said in paced.last_status.message
    assert {m.enrich_tries for m, _job in await matches()} == {0}  # not a try of the posting

    chrome.default = MemberPosting(POSTING, "external")
    for _ in range(3):  # meanwhile nothing is read: a signed-in site is never read signed out
        clock.pass_time(421)
        await paced.tick()
    assert len(chrome.opened) == 1 and chrome.attached == 1  # the Chrome is left alone
    assert "posting" not in kinds(board)  # no posting of the site is fetched signed out
    clock.pass_time(86400)
    await paced.tick()
    assert len(chrome.opened) == 2  # a day later the last posting is read there again
    assert said not in (await paced.status()).text


async def test_while_a_form_has_the_chrome_the_site_waits_and_is_not_read_signed_out(
    clock, board, chrome
):
    # Fix 4: when the signed-in reader is held by a form, the posting waits for the Chrome; it
    # is never downgraded to a signed-out request.
    await setup(["robotics engineer"], ("Paris",))
    board.pages["/jobs/search/"] = (200, {}, search_page([
        card(61, "Robotics Engineer", company="Co 1"),
        card(62, "Robotics Engineer", company="Co 2"),
    ]))
    board.default = (200, {}, posting_page(POSTING))
    chrome.app.state.apply_engine.busy = True
    paced = search(board, chrome=chrome)
    await paced.top_up()
    await paced.tick()
    said = "LinkedIn postings wait for the JobPilot Chrome: a form has the JobPilot Chrome"
    assert said in (await paced.status()).text
    clock.pass_time(421)
    await paced.tick()
    # Nothing is opened in the Chrome, the Chrome is not even looked at, and no posting of the
    # site leaves signed out: only the search was sent.
    assert chrome.opened == [] and chrome.attached == 0
    assert kinds(board) == ["search"]
    chrome.app.state.apply_engine.busy = False
    clock.pass_time(421)
    await paced.tick()
    # Once the form gives the Chrome back, the posting is read there, still never signed out.
    assert len(chrome.opened) == 1 and kinds(board) == ["search"]
    assert said not in (await paced.status()).text


@pytest.mark.parametrize("why", ["not running", "signed out"])
async def test_without_a_usable_chrome_the_site_waits_and_is_not_read_signed_out(
    clock, board, chrome, why
):
    # Fix 4: with no usable signed-in Chrome, a signed-in site's postings wait for it; they are
    # never fetched signed out. Only the searches of the site go on.
    chrome.running, chrome.session = why != "not running", "signed_out"
    await setup(["robotics engineer", "ros developer", "control engineer"], ("Paris",))
    board.pages["/jobs/search/"] = titles_page(["Robotics Engineer"])
    board.default = (200, {}, posting_page(POSTING))
    paced = search(board, chrome=chrome)
    await paced.top_up()
    for tick in range(5):
        await paced.tick()
        if tick == 3:  # the owner sees that the postings wait, and why
            reason = "not running" if why == "not running" else "not signed in there"
            said = (
                "LinkedIn postings wait for the JobPilot Chrome: "
                f"the JobPilot Chrome is {reason}"
            )
            assert said in (await paced.status()).text
        clock.pass_time(421)
    assert chrome.opened == []
    assert "posting" not in kinds(board) and set(kinds(board)) == {"search"}
    assert await budget.waits("127.0.0.1#signed-in") is None  # none of the day's reads was used
    # It is looked at again after a few minutes, not at every tick.
    assert chrome.attached <= 1 + 5 * 421 // int(chrome_reader.AWAY_RETRY_S)


async def test_a_site_the_owner_did_not_allow_is_never_opened_in_the_chrome(clock, board, chrome):
    from backend.browser import choices

    choices.remember_sites([])
    await setup(["robotics engineer", "ros developer"], ("Paris",))
    board.pages["/jobs/search/"] = titles_page(["Robotics Engineer"])
    board.default = (200, {}, posting_page(POSTING))
    paced = search(board, chrome=chrome)
    await paced.top_up()
    for _ in range(4):
        await paced.tick()
        clock.pass_time(421)
    assert chrome.opened == [] and chrome.attached == 0
    assert kinds(board) == ["search", "posting", "search", "posting"]  # as before: in turns
    assert "JobPilot Chrome" not in (await paced.status()).text


async def test_a_page_without_description_is_a_try_and_two_in_a_row_stop_the_reader(
    clock, board, chrome, monkeypatch
):
    monkeypatch.setattr(settings, "ENRICH_DAILY_MAX", 0)  # no signed-out posting page here
    await setup(["robotics engineer"], ("Paris",))
    board.pages["/jobs/search/"] = (200, {}, search_page([
        card(70 + n, f"Robotics Engineer {n}", company=f"Co {n}") for n in range(3)
    ]))
    chrome.default = None  # the page shows no description
    paced = search(board, chrome=chrome)
    await paced.top_up()
    await paced.tick()
    for _ in range(4):
        clock.pass_time(421)
        await paced.tick()
    assert len(chrome.opened) == 2 and len(set(chrome.opened)) == 2
    assert sorted(m.enrich_tries for m, _job in await matches()) == [0, 1, 1]
    stopped = await budget.waits("127.0.0.1#signed-in")
    assert stopped.kind == "refused" and "pages without a description" in stopped.reason
    assert "showed pages without a description in the JobPilot Chrome" in (
        await paced.status()
    ).text


async def test_a_posting_that_is_gone_is_a_try_and_does_not_stop_the_reader(
    clock, board, chrome, monkeypatch
):
    monkeypatch.setattr(settings, "ENRICH_DAILY_MAX", 0)  # no signed-out posting page here
    await setup(["robotics engineer"], ("Paris",))
    board.pages["/jobs/search/"] = (200, {}, search_page([
        card(80 + n, f"Robotics Engineer {n}", company=f"Co {n}") for n in range(3)
    ]))
    chrome.default = chrome_reader.Gone("HTTP 404")
    paced = search(board, chrome=chrome)
    await paced.top_up()
    await paced.tick()
    for _ in range(4):
        clock.pass_time(421)
        await paced.tick()
    # Each posting was looked at once; three gone postings say nothing against the reader.
    assert len(chrome.opened) == 3 and len(set(chrome.opened)) == 3
    assert [m.enrich_tries for m, _job in await matches()] == [1, 1, 1]
    held = await budget.waits("127.0.0.1#signed-in")
    assert held is None or held.kind != "refused"
    assert "showed" not in (await paced.status()).text


@pytest.mark.parametrize("failure, tries", [
    (chrome_reader.NoAnswer("TimeoutError"), 0),  # the page did not load: not a try
    (RuntimeError("the reader itself fails"), 1),  # a try, so the posting is not opened for ever
])
async def test_reads_without_an_answer_pause_the_reader_and_never_loop_on_one_posting(
    clock, board, chrome, failure, tries
):
    await setup(["robotics engineer"], ("Paris",))
    board.pages["/jobs/search/"] = (200, {}, search_page([
        card(90 + n, f"Robotics Engineer {n}", company=f"Co {n}") for n in range(6)
    ]))
    board.default = (429, {}, "<title>Too many requests</title>")  # every signed-out posting
    chrome.default = failure
    paced = search(board, chrome=chrome)
    await paced.top_up()
    await paced.tick()
    for _ in range(6):  # 42 minutes
        clock.pass_time(421)
        await paced.tick()
    # Three different postings, then the reader is left alone for an hour.
    assert len(chrome.opened) == 3 and len(set(chrome.opened)) == 3
    assert sorted(m.enrich_tries for m, _job in await matches()) == [0] * 3 + [tries] * 3
    said = (
        "LinkedIn postings wait for the JobPilot Chrome: its pages did not load in the "
        "JobPilot Chrome"
    )
    assert said in (await paced.status()).text
    assert (await budget.waits("127.0.0.1#signed-in")) is None  # a pause, not the day's stop
    assert "posting" not in kinds(board)  # Fix 4: never fetched signed out while paused
    clock.pass_time(3601)  # the pause is over; no signed-out page was refused to wait on
    await paced.tick()
    assert len(chrome.opened) == 4


async def test_a_stop_that_cannot_be_written_holds_is_shown_and_is_written_later(
    clock, board, chrome, monkeypatch
):
    monkeypatch.setattr(settings, "ENRICH_DAILY_MAX", 0)  # no signed-out posting page here
    await setup(["robotics engineer"], ("Paris",))
    board.pages["/jobs/search/"] = (200, {}, search_page([
        card(30 + n, f"Robotics Engineer {n}", company=f"Co {n}") for n in range(3)
    ]))
    chrome.default = chrome_reader.Objection("a check page")
    settle, locked = budget.settle, [True]

    async def settle_on_a_locked_database(ticket, *, refused, **rest):
        if refused and locked[0]:
            raise OperationalError("UPDATE host_budgets", {}, Exception("database is locked"))
        return await settle(ticket, refused=refused, **rest)

    monkeypatch.setattr(budget, "settle", settle_on_a_locked_database)
    paced = search(board, chrome=chrome)
    await paced.top_up()
    await paced.tick()
    for _ in range(4):
        clock.pass_time(421)
        await paced.tick()
    assert len(chrome.opened) == 1  # the stop holds without the row
    said = "LinkedIn showed a check page in the JobPilot Chrome: no posting is read there before"
    assert said in (await paced.status()).text
    held = await budget.waits("127.0.0.1#signed-in")
    assert held is None or held.kind != "refused"
    locked[0] = False
    clock.pass_time(421)
    await paced.tick()
    held = await budget.waits("127.0.0.1#signed-in")
    assert held is not None and held.kind == "refused"  # now it also holds across a restart
    assert len(chrome.opened) == 1 and said in (await paced.status()).text


async def test_what_another_reader_concluded_about_applying_is_kept(clock, board, chrome):
    await setup(["robotics engineer"], ("Paris",))
    board.pages["/jobs/search/"] = (200, {}, search_page([card(21, "Robotics Engineer")]))
    paced = search(board, chrome=chrome)
    await paced.top_up()
    await paced.tick()
    async with AsyncSessionLocal() as db:
        job = (await db.scalars(select(Job))).one()
        job.apply_method = "easy_apply"
        await db.commit()
    clock.pass_time(421)
    await paced.tick()
    (_match, job), = await matches()
    assert job.description == POSTING and job.apply_method == "easy_apply"


def test_refresh_route_returns_at_once_with_the_plan(test_app):
    
    async def keywords():
        async with AsyncSessionLocal() as db:
            db.add(SearchSettings(id=1, keywords={"include": ["robotics engineer", "ros"]},
                                  locations={"items": ["Paris", "Lyon"]}))
            await db.commit()
            return len([s for s in (await db.scalars(select(JobSource))).all()
                        if boards.is_paced(s) and s.enabled])

    boards_on = asyncio.run(keywords())
    runner = test_app.app.state.batch_runner
    runner.run_batch = AsyncMock(return_value=None)
    first = test_app.post("/api/queue/refresh")
    assert first.status_code == 200 and first.json()["status"] == "started"
    assert boards_on >= 1 and first.json()["plan"]["waiting"] == 4 * boards_on
    assert "allows few requests: 0 of 4 searches done" in first.json()["message"]
    again = test_app.post("/api/queue/refresh")
    assert again.json()["plan"]["waiting"] == 4 * boards_on
    status = test_app.get("/api/queue/status").json()
    assert status["plan"]["waiting"] == 4 * boards_on and "searches done" in status["plan"]["text"]

    async def no_budget_row():
        async with AsyncSessionLocal() as db:
            return (await db.scalars(select(HostBudget))).all()

    assert asyncio.run(no_budget_row()) == []  # the route itself asked no site


# ── Fix 1: the demand gate counts actionable demand, with a bounded undecided cap ──


async def _add_described_matches(n: int, triage: str | None, digest: str) -> None:
    """Add ``n`` jobs, each with one described ``triage`` match carrying ``digest``."""
    from tests.factories import make_job, make_job_match

    async with AsyncSessionLocal() as db:
        for number in range(n):  # Each its own posting: one posting counts once.
            job = make_job(unique=True, title=f"{triage} {n} {number}",
                           description="A long enough description. " * 4)
            db.add(job)
            await db.flush()
            db.add(make_job_match(job_id=job.id, status="new", triage=triage,
                                  criteria_hash=digest, provisional=False))
        await db.commit()


async def test_a_maybe_backlog_does_not_throttle_but_actionable_demand_does():
    """Fix 1: ~26 ``maybe`` + 4 ``apply`` (the live shape) does not throttle discovery; piling
    up actionable (``apply``) demand to the threshold does. ``maybe`` is never counted as
    actionable because autopilot never picks it."""
    from backend.monitor.shortlist import criteria_hash

    criteria = {"must_have": ["robotics"]}
    digest = criteria_hash(criteria)
    async with AsyncSessionLocal() as db:
        db.add(SearchSettings(id=1, keywords={"include": ["x"]}, locations={"items": ["Paris"]},
                              min_match_score=30.0, criteria=criteria, daily_limit=10))
        await db.commit()

    async def gate():
        async with AsyncSessionLocal() as db:
            row = (await db.scalars(select(SearchSettings).limit(1))).first()
            return await plan.reading_is_throttled(db, row)

    await _add_described_matches(26, "maybe", digest)
    await _add_described_matches(4, "apply", digest)
    throttled, actionable, undecided = await gate()
    assert (actionable, undecided) == (4, 0)  # ``maybe`` is decided: not undecided
    assert not throttled
    # Fill actionable demand to the threshold: now discovery is throttled.
    await _add_described_matches(26, "apply", digest)
    throttled, actionable, _undecided = await gate()
    assert actionable == 30 and throttled
    assert await PacedSearch(MagicMock())._next_readings() == {}  # the gate honours it


async def test_the_undecided_backlog_cap_throttles_discovery_on_its_own():
    """Fix 1: a runaway undecided (unjudged) backlog is bounded by its own cap, so the
    actionable gate cannot be traded for unlimited reading."""
    from backend.monitor.shortlist import criteria_hash

    digest = criteria_hash({})
    async with AsyncSessionLocal() as db:
        db.add(SearchSettings(id=1, keywords={"include": ["x"]}, locations={"items": ["Paris"]},
                              min_match_score=30.0, daily_limit=2))  # undecided_cap = 20
        await db.commit()

    async def gate():
        async with AsyncSessionLocal() as db:
            row = (await db.scalars(select(SearchSettings).limit(1))).first()
            return await plan.reading_is_throttled(db, row)

    await _add_described_matches(19, None, digest)
    throttled, actionable, undecided = await gate()
    assert (actionable, undecided) == (0, 19) and not throttled  # no apply, below the cap
    await _add_described_matches(1, None, digest)  # reaches the cap
    throttled, actionable, undecided = await gate()
    assert (actionable, undecided) == (0, 20) and throttled
    assert await PacedSearch(MagicMock())._next_readings() == {}


@pytest.mark.parametrize("html, expected", [
    ("<p>Aucune offre ne correspond</p>", True),
    ("<h1>0 résultats</h1>", True),
    ("<p>No jobs found</p>", True),
    ("<title>Just a moment...</title>", False),
    ("<p>10 offres</p>", False),
    ("", False),
    ("Casino jobs in Paris. Please verify you are a human", False),
    ("Piano positions", False),
    ("<template><p>No results</p></template><p>Jobs</p>", False),
    ('<div hidden><p>No results</p></div><p>Jobs</p>', False),
    ("<p>Aucune offre</p>", True),
    ("0 offres", True),
    ("No jobs found", True),
    ("<p>aucun résultat</p>", True),
    ("<p>No results</p>", True),
    ("<!-- No results --><p>Jobs</p>", False),
    ("<p>No vacancies</p>", True),
    ("<p>No<b> jobs</b> found</p>", True),
    ("<p>Remote (0 jobs)</p><p>Jobs</p>", False),
    ("<label>Stage 0 offre</label><p>Jobs</p>", False),
    ('<p class="alert sr-only">No results</p><p>Jobs</p>', False),
    ('<p style="visibility: hidden">No results</p><p>Jobs</p>', False),
    ("<h1>0 jobs</h1>", True),
])
def test_says_empty(html, expected):
    assert plan._says_empty(html) is expected


async def test_maybe_described_matches_no_longer_count_as_undecided():
    from backend.monitor.shortlist import criteria_hash

    digest = criteria_hash({})
    await _add_described_matches(3, "maybe", digest)
    async with AsyncSessionLocal() as db:
        assert await plan.undecided_waiting(db) == 0
    await _add_described_matches(2, None, digest)  # unjudged: still undecided
    async with AsyncSessionLocal() as db:
        assert await plan.undecided_waiting(db) == 2


# ── Results pages in the signed-in JobPilot Chrome ────────────────────────────


def results_page(titles) -> str:
    return "<html><body><main>" + "".join(
        f"<div data-job='{4200000000 + i}'><h3>{title}</h3><p>Co {i}</p><em>Lyon</em></div>"
        for i, title in enumerate(titles)
    ) + "</main><p>No results for your saved filter</p></body></html>"


@pytest.fixture
def chrome_search(monkeypatch, chrome):
    """Searches in the signed-in Chrome switched on, at any hour; ``results`` is the page."""
    monkeypatch.setattr(settings, "CHROME_SEARCH_SITES", ("linkedin",))
    monkeypatch.setattr(chrome_reader, "search_hours", lambda *_: True)
    # Midnight: the tests must not depend on the time zone of the computer.
    monkeypatch.setattr(chrome_reader, "search_start", lambda _site, day: datetime(
        day.year, day.month, day.day))
    chrome.results, chrome.searched = results_page(["Robotics Engineer", "ROS Developer"]), []

    async def read_results(_context, url, seen=None):
        chrome.searched.append(url)
        if isinstance(chrome.results, Exception):
            raise chrome.results
        return chrome.results

    monkeypatch.setattr(chrome_reader, "read_results", read_results)
    site_map.save("www.linkedin.com", site_map.SiteMap(
        card="//div[@data-job]", id=r"^(\d+)$", title=".//h3", company=".//p", place=".//em",
        link="https://www.linkedin.com/jobs/view/{}/",
    ))
    return chrome


async def test_a_known_place_is_searched_in_the_chrome_and_another_one_signed_out(
    searches_only, clock, board, chrome_search
):
    await setup(["robotics engineer"], ("France", "Greece"))
    board.pages["/jobs/search/"] = titles_page(["Control Engineer"])
    paced = search(board, chrome=chrome_search)
    status = await paced.top_up()
    assert "1 search under way in the JobPilot Chrome" in status.text
    await paced.tick()
    assert len(chrome_search.searched) == 1 and "geoId=105015875" in chrome_search.searched[0]
    assert len(board.requests) == 1 and "location=Greece" in board.requests[0][1]
    assert {i.location: (i.pending, i.last_found) for i in await items()} == {
        "France": (False, 2), "Greece": (False, 1)}
    found = {job.title: job.url for _match, job in await matches()}
    assert found["ROS Developer"] == "https://www.linkedin.com/jobs/view/4200000001/"


async def test_a_page_in_a_new_layout_is_an_error_and_never_zero_jobs(
    searches_only, clock, board, chrome_search, monkeypatch
):
    monkeypatch.setattr(shortlist, "_models", AsyncMock(return_value=[]))
    monkeypatch.setattr(site_map, "_pause_until", {})
    # The page also says "No results" about a filter: the words must not hide the list.
    chrome_search.results = results_page(["A", "B", "C", "D"]).replace("data-job", "data-key")
    await setup(["robotics engineer", "ros developer", "control engineer"], ("France",))
    paced = search(board, chrome=chrome_search)
    await paced.top_up()
    for _ in range(12):
        await paced.tick()
        clock.pass_time(400)
    found = await items()
    assert all(i.last_found is None and i.last_error.startswith("The page was not read")
               for i in found)
    assert len(chrome_search.searched) == 4  # no page after the one that no model could map
    assert all(i.pending for i in found) and board.requests == []
    assert "held back in the JobPilot Chrome: its pages cannot be read" in (
        await paced.status()).text


async def test_a_page_that_was_slow_is_opened_again_before_a_model_is_asked(
    searches_only, clock, board, chrome_search, monkeypatch
):
    monkeypatch.setattr(shortlist, "_models", models := AsyncMock(return_value=[]))
    good, chrome_search.results = chrome_search.results, "<html><body>Home Jobs</body></html>"
    await setup(["robotics engineer"], ("France",))
    paced = search(board, chrome=chrome_search)
    await paced.top_up()
    await paced.tick()
    chrome_search.results = good
    clock.pass_time(400)
    await paced.tick()
    (item,) = await items()
    assert (item.pending, item.last_found) == (False, 2) and models.await_count == 0


async def test_a_chrome_that_is_away_does_not_hold_back_the_signed_out_places(
    searches_only, clock, board, chrome_search, monkeypatch
):
    monkeypatch.setattr(settings, "SEARCH_REPEAT_HOURS", 24)
    chrome_search.running = False
    await setup(["robotics engineer"], ("France", "Greece"))
    board.pages["/jobs/search/"] = titles_page(["Control Engineer"])
    paced = search(board, chrome=chrome_search)
    await paced.top_up()
    for _ in range(3 * 24):
        await paced.tick()
        clock.pass_time(3600)
    assert len(board.requests) >= 3 and all("Greece" in r[1] for r in board.requests)
    await paced.tick()
    assert chrome_search.searched == []
    assert "held back in the JobPilot Chrome: the JobPilot Chrome is not running" in (
        await paced.status()).text


async def test_the_chrome_is_searched_once_on_each_calendar_day(
    searches_only, clock, board, chrome_search, monkeypatch
):
    monkeypatch.setattr(settings, "SEARCH_REPEAT_HOURS", 12)
    hours = {0: 15, 1: 9, 2: 12}  # a later start must not move the next day's search
    first = chrome_reader._local_now().date()
    monkeypatch.setattr(chrome_reader, "search_hours", lambda _site, now: (
        hours.get((now.date() - first).days, 9) <= now.hour < 20))
    await setup(["robotics engineer"], ("France",))
    paced = search(board, chrome=chrome_search)
    await paced.top_up()
    days = []
    for _ in range(4 * 24):
        before = len(chrome_search.searched)
        await paced.tick()
        days += [chrome_reader._local_now().date()] * (len(chrome_search.searched) - before)
        clock.pass_time(3600)
    assert len(days) >= 3 and len(set(days)) == len(days)
    assert [(b - a).days for a, b in zip(days, days[1:], strict=False)] == [1] * (len(days) - 1)


async def test_postings_leave_the_days_pages_that_the_searches_need(
    clock, board, chrome_search, monkeypatch
):
    monkeypatch.setattr(settings, "CHROME_READ_DAILY", 3)
    await setup(["robotics engineer"], ("France", "Greece"))
    board.pages["/jobs/search/"] = titles_page(["Robotics Engineer", "ROS Developer", "ROS 2"])
    monkeypatch.setattr(chrome_reader, "search_hours", lambda *_: False)
    paced = search(board, chrome=chrome_search)
    await paced.top_up()
    for _ in range(6):
        await paced.tick()
        clock.pass_time(421)
    assert len(chrome_search.opened) == 2  # the third page is kept
    monkeypatch.setattr(chrome_reader, "search_hours", lambda *_: True)
    await paced.tick()
    assert len(chrome_search.searched) == 1


async def test_the_chrome_is_not_searched_outside_its_hours_or_when_it_is_not_switched_on(
    searches_only, clock, board, chrome_search, monkeypatch
):
    monkeypatch.setattr(chrome_reader, "search_hours", lambda *_: False)
    await setup(["robotics engineer"], ("France",))
    board.pages["/jobs/search/"] = titles_page(["Control Engineer"])
    paced = search(board, chrome=chrome_search)
    await paced.top_up()
    await paced.tick()
    assert chrome_search.searched == [] and board.requests == []
    monkeypatch.setattr(settings, "CHROME_SEARCH_SITES", ())
    await paced.tick()
    assert chrome_search.searched == [] and len(board.requests) == 1
