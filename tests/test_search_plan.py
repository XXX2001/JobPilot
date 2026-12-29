"""The paced board search, end to end against a local server: plan, pace, rank, descriptions."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock
from urllib.parse import quote_plus

import pytest
from sqlalchemy import select

from backend.config import settings
from backend.database import AsyncSessionLocal
from backend.models.job import HostBudget, Job, JobMatch, JobSource, SearchPlanItem
from backend.models.user import SearchSettings
from backend.monitor import shortlist
from backend.scraping import boards, budget, plan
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


def search(board, llm=None) -> PacedSearch:
    llm = llm or MagicMock(generate_text=AsyncMock(return_value=""))
    return PacedSearch(LocalFetcher(board.url, llm))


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
    assert set(by_title) == {"Robotics Technician", "Robotics Engineer", "Senior Robotics Engineer"}
    assert all(m.provisional and m.score == 50.0 for m in by_title.values())  # flat scores
    ranks = {title: m.pre_score for title, m in by_title.items()}
    assert ranks["Robotics Engineer"] >= ranks["Senior Robotics Engineer"] > ranks[
        "Robotics Technician"] > 0
    job = next(job for _m, job in stored if job.title == "Robotics Engineer")
    assert job.external_id == "li-12" and job.source_id is not None
    assert "4 jobs found, 3 new matches" in paced.last_status.message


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


async def test_no_description_is_read_while_enough_described_jobs_wait(clock, board):
    await setup(["robotics engineer"], ("Paris",), daily_limit=1)  # enough = 3 described jobs
    board.pages["/jobs/search/"] = (200, {}, search_page([
        card(70 + n, f"Robotics Engineer {n}", company=f"Co {n}") for n in range(5)
    ]))
    board.pages.update({
        f"/jobs/view/{70 + n}/": (200, {}, posting_page(f"{POSTING} Team {n}.")) for n in range(5)
    })
    paced = search(board)
    await paced.top_up()
    for _ in range(8):
        await paced.tick()
        clock.pass_time(421)
    assert len([path for path in board.paths if "/jobs/view/" in path]) == 3
    status = await paced.status()
    assert status.to_read == 2 and "none is read while 3 described jobs wait" in status.text
    # The owner handles one: reading goes on.
    async with AsyncSessionLocal() as db:
        described = (await db.scalars(
            select(JobMatch).where(JobMatch.provisional.is_(False)))).first()
        described.status = "skipped"
        await db.commit()
    await paced.tick()
    assert len([path for path in board.paths if "/jobs/view/" in path]) == 4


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
