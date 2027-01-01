"""The first visit to a site that the owner added, and the visits after it.

An invented employer answers on this computer. JobPilot opens it with its own browser, whose
only name lookup is that server, so no page can come from anywhere else. Only the model is
replaced: it says what a person would see on each page, and every question is counted.
"""

from __future__ import annotations

import re
import threading
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from urllib.parse import parse_qs, quote, unquote

import httpx
import pytest
from fastapi import HTTPException
from sqlalchemy import select

from backend.api import sites as routes
from backend.config import settings
from backend.database import AsyncSessionLocal
from backend.models.job import HostBudget, Job, JobSource, SearchPlanItem
from backend.models.user import SearchSettings
from backend.scraping import budget, feeds, first_visit, plain_browser, readings, site_map, ways
from backend.scraping import plan as plan_module
from backend.scraping.chrome_reader import ChromePostings
from backend.scraping.known_sites import Query
from backend.scraping.plan import PacedSearch
from backend.scraping.scrapling_fetcher import ScraplingFetcher
from backend.scraping.source_health import SourceHealthTracker
from tests.test_budget import Clock

HOME = "http://www.employer.example/"
TEXT = "You keep the robots of the line running and repair them. " * 8
OPEN = {"welder": ["Welder Nord", "Welder Sud", "Night Welder"],
        "technician": ["Robot Technician", "Lab Technician", "Line Technician", "Technician Lead"]}


def document(body: str, head: str = "") -> str:
    return f"<html><head><title>Employer</title>{head}</head><body>{body}</body></html>"


def results(word: str = "", head: str = "", tag: str = "li") -> str:
    jobs = OPEN.get(word, []) if word else [job for jobs in OPEN.values() for job in jobs]
    cards = "".join(
        f"<{tag} class='job-card'><a href='/job/{quote(job)}/?from=list'>{job}</a>"
        f"<span class='job-place'>Lyon, France</span></{tag}>" for job in jobs)
    form = "<form method=post action=/search><input type=search name=word></form>"
    return document(f"<nav><a href=/about>About</a></nav>{form}<div>{cards}</div>", head)


def feed(word: str, *, newest_first: bool = True) -> str:
    days = range(28, 20, -1) if newest_first else range(20, 28)
    items = "".join(
        f"<item><title>{job} (m/f) (Lyon, FR, 69000)</title><link>{HOME}job/{quote(job)}/</link>"
        f"<pubDate>Mon, {day} Dec 2026 08:00:00 GMT</pubDate>"
        f"<description>&lt;p&gt;{TEXT}&lt;/p&gt;</description></item>"
        for job, day in zip(OPEN[word], days, strict=False))
    return f"<?xml version='1.0' encoding='UTF-8'?><rss><channel>{items}</channel></rss>"


class Employer:
    """``pages``: host and path -> HTML, or a status. The search is a form that is posted and
    answered with a redirect to an address with the word in its path."""

    def __init__(self) -> None:
        self.asked: list[str] = []
        self.pages: dict[str, str | int] = {
            "www.employer.example/": document("<a href=/careers>Work with us</a>"),
            "www.employer.example/careers": results(),
        }
        employer = self

        class Handler(BaseHTTPRequestHandler):
            def answer(self, status: int, body: str = "", **headers: str) -> None:
                self.send_response(status)
                kind = "application/rss+xml" if body.startswith("<?xml") else "text/html"
                self.send_header("Content-Type", f"{kind}; charset=utf-8")
                self.send_header("Content-Length", str(len(body.encode())))
                for name, value in headers.items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(body.encode())

            def do_GET(self):  # noqa: N802
                path = self.headers["Host"].split(":")[0] + unquote(self.path.split("?")[0])
                if path.endswith("favicon.ico"):
                    return self.answer(404)
                employer.asked.append(path)
                page = employer.pages.get(path) or employer.made(path)
                if isinstance(page, str) and page.startswith("http"):
                    return self.answer(302, Location=page)
                return self.answer(page, **{"Retry-After": "86400"}) if isinstance(page, int) else self.answer(200, page)

            def do_POST(self):  # noqa: N802
                body = self.rfile.read(int(self.headers["Content-Length"])).decode()
                self.answer(303, Location="/search/" + quote("/".join(
                    words[0] for words in parse_qs(body).values())))

            def log_message(self, *args):
                pass

        self.head, self.tag, self.newest_first, self.knows_places = "", "li", True, True
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def made(self, path: str) -> str | int:
        """The pages of a search, of its feed and of a job."""
        parts = path.split("/")[1:]
        match parts:
            case ["search", word]:
                return results(word, self.head.format(word), self.tag)
            case ["search", word, _place]:
                return results(word) if self.knows_places else document("<p>Nothing found</p>")
            case ["feed", word]:
                return feed(word, newest_first=self.newest_first)
            case ["job", job, ""]:
                return document(f"<h1>{job}</h1><main class='job-text'>{TEXT}</main>")
            case _:
                return 404


LINKS = re.compile(r'<a href="([^"]+)">(?:Work with us|Our jobs)')


@pytest.fixture
def model(monkeypatch):
    """Sees on each page what a person sees there, and keeps the kinds of its answers."""
    said: list[str] = []

    async def ask(prompt: str, schema: dict) -> dict[str, str]:
        empty = dict.fromkeys(schema["required"], "")
        page = prompt.split("<page>")[1]
        if card := re.search(r"<(\w+) class=\"job-card\"", page):
            answer = {"kind": "list", "card": f"//{card[1]}[@class='job-card']", "title": ".//a",
                      "place": ".//span", "link": ".//a/@href"}
            if "keyword_box" in empty and "type=\"search\"" in page:
                answer["keyword_box"] = "//input[@name='word']"
                answer["place_box"] = "//input[@name='place']" * ("name=\"place" in page)
        elif "job-text" in page:
            answer = {"kind": "posting", "text": "//main"}
        elif LINKS.search(page):
            answer = {"kind": "leads", "leads": "//a/@href"}
        elif "robot" in page:
            answer = {"kind": "wall"}
        else:
            answer = {"kind": "empty"}
        said.append(answer["kind"])
        return empty | answer

    monkeypatch.setattr(site_map, "ask_model", ask)
    return said


@pytest.fixture
def employer(monkeypatch, tmp_path):
    made = Employer()
    port = made.server.server_address[1]
    monkeypatch.setattr(
        plain_browser, "_PUBLIC_ONLY", f"--host-resolver-rules=MAP * 127.0.0.1:{port}")

    class Local(httpx.AsyncHTTPTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            request.url = request.url.copy_with(host="127.0.0.1", port=port)
            return await super().handle_async_request(request)

    client = httpx.AsyncClient
    monkeypatch.setattr(
        feeds.httpx, "AsyncClient", lambda **kwargs: client(transport=Local(), **kwargs))
    monkeypatch.setattr(plain_browser, "is_public", AsyncMock(return_value=True))
    monkeypatch.setattr(settings, "jobpilot_data_dir", str(tmp_path))
    monkeypatch.setattr(first_visit, "PAUSE_S", (0, 0))
    monkeypatch.setattr(plain_browser, "STILL_S", 0.2)
    monkeypatch.setattr(plain_browser, "_POLL_S", 0.05)
    monkeypatch.setattr(readings, "_GATE_TIME", timedelta(days=-3650))
    yield made
    made.server.shutdown()
    made.server.server_close()


@pytest.fixture
def clock(monkeypatch):
    return Clock(monkeypatch)


async def add(url: str = HOME, keywords=("welder", "technician"), **config) -> int:
    async with AsyncSessionLocal() as db:
        for source in await db.scalars(select(JobSource)):
            source.enabled = False
        db.add(SearchSettings(id=1, keywords={"include": list(keywords)}, min_match_score=0.0,
                              locations={"items": ["France"]}, daily_limit=10))
        source = JobSource(name="employer", type="lab_url", url=url, enabled=True,
                           config={"display_name": "The Employer"} | config)
        db.add(source)
        await db.commit()
        return source.id


def new_plan() -> PacedSearch:
    return PacedSearch(ScraplingFetcher(MagicMock()), SourceHealthTracker(), ChromePostings(
        SimpleNamespace(), MagicMock()))


async def jobs() -> dict[str, Job]:
    async with AsyncSessionLocal() as db:
        return {job.title: job for job in await db.scalars(select(Job))}


async def searches() -> dict[str, tuple[bool, int | None, str | None]]:
    async with AsyncSessionLocal() as db:
        return {item.keyword: (item.pending, item.last_found, item.last_error)
                for item in await db.scalars(select(SearchPlanItem))}


async def test_from_a_home_page_to_a_map_that_later_visits_use_without_a_model(
    employer, model, clock
):
    plan, source_id = new_plan(), await add()
    visit = await plan.first_visit(source_id)
    assert visit.way == ways.Pages(address="http://www.employer.example/search/{keyword}")
    # Home page, list, search, one posting: the home page, the list and the posting were asked about.
    assert model == ["leads", "list", "posting"]
    assert [path.removeprefix("www.employer.example") for path in employer.asked] == [
        "/", "/careers", "/careers", "/search/welder", "/job/Welder Nord/"]
    found = await jobs()
    assert set(found) == set(OPEN["welder"])
    first = found["Welder Nord"]
    assert (first.company, first.country) == ("The Employer", "")  # its place says where it is
    assert first.location == "Lyon, France" and first.description == TEXT.strip()
    assert await searches() == {"welder": (False, 3, None), "technician": (True, None, None)}

    # After a restart, everything that the first visit learnt is there.
    plan = new_plan()
    for _ in range(4):
        clock.pass_time(800)
        await plan.tick()
    found = await jobs()
    assert len(found) == 7 and (await searches())["technician"] == (False, 4, None)
    assert sum(job.description == TEXT.strip() for job in found.values()) >= 3
    assert model == ["leads", "list", "posting"]


@pytest.mark.parametrize("knows_places", [True, False])
async def test_the_place_is_part_of_the_search_where_the_site_knows_it(
    employer, model, knows_places
):
    employer.knows_places = knows_places
    employer.pages["www.employer.example/careers"] = results().replace(
        "name=word>", "name=word><input type=text name=place><button>Search</button>")
    visit = await new_plan().first_visit(await add(HOME + "careers"))
    place = "/{place}" * knows_places
    assert visit.way.address == "http://www.employer.example/search/{keyword}" + place
    assert set(await jobs()) == set(OPEN["welder"])


async def test_a_new_layout_is_learnt_by_a_later_visit(employer, model, clock):
    plan, source_id = new_plan(), await add(HOME + "careers", keywords=("welder",))
    await plan.first_visit(source_id)
    employer.tag = "section"
    OPEN["welder"].append("Welder Est")
    try:
        await plan.top_up()
        clock_steps = 0
        while (await searches())["welder"][0] and clock_steps < 6:
            clock.pass_time(800)
            clock_steps += 1
            await plan.tick()
    finally:
        OPEN["welder"].remove("Welder Est")
    assert (await searches())["welder"] == (False, 4, None) and model.count("list") == 2


@pytest.mark.parametrize("newest_first", [True, False])
async def test_the_feed_of_a_search_is_used_when_it_begins_with_the_newest_job(
    employer, model, clock, newest_first
):
    employer.newest_first = newest_first
    employer.head = "<link rel=alternate type=application/rss+xml href='/feed/{}'>"
    plan, source_id = new_plan(), await add(HOME + "careers")
    visit = await plan.first_visit(source_id)
    if not newest_first:  # it is cut off at the new end: the page shows more
        assert visit.way.kind == "pages" and model == ["list", "posting"]
        return
    assert visit.way == ways.Feed(address="http://www.employer.example/feed/{keyword}")
    clock.pass_time(800)
    await plan.tick()
    found = await jobs()
    assert model == ["list"] and len(found) == 7
    assert {(job.location, job.description) for job in found.values()} == {
        ("Lyon, FR, 69000", TEXT.strip())}


@pytest.mark.parametrize("leads", ["link", "redirect"])
async def test_another_site_is_visited_only_after_the_owner_agreed(employer, model, leads):
    employer.pages["www.employer.example/"] = document(
        "<a href='http://jobs.platform.example/all'>Our jobs</a>") if leads == "link" else (
        "http://jobs.platform.example/all")
    employer.pages["jobs.platform.example/all"] = results().replace("type=search", "type=hidden")
    plan, source_id = new_plan(), await add()
    assert await plan.first_visit(source_id) == ways.Asks(
        address="http://jobs.platform.example/all")
    assert employer.asked == ["www.employer.example/"] and await jobs() == {}
    visit = await plan.first_visit(source_id, confirmed=True)
    # No search can be learnt there: the whole list is one search.
    assert visit.way == ways.Pages(address="http://jobs.platform.example/all")
    assert len(await jobs()) == 7 and await searches() == {"": (False, 7, None)}


async def test_postings_on_another_site_wait_for_the_owner_too(employer, model, clock):
    employer.pages["www.employer.example/careers"] = results().replace(
        "'/job/", "'http://jobs.platform.example/job/").replace("type=search", "type=hidden")
    plan, source_id = new_plan(), await add(HOME + "careers")
    assert (await plan.first_visit(source_id)).kind == "asks"
    assert employer.asked == ["www.employer.example/careers"]
    clock.pass_time(800)
    assert (await plan.first_visit(source_id, confirmed=True)).kind == "learnt"
    assert employer.asked[-1].startswith("jobs.platform.example/job/")


async def test_a_refused_posting_stops_the_site_but_what_was_learnt_stays(employer, model):
    employer.pages["www.employer.example/job/Welder Nord/"] = 403
    visit = await new_plan().first_visit(await add(HOME + "careers"))
    assert visit.kind == "learnt" and len(await jobs()) == 3
    assert (await budget.waits(HOME)).kind == "refused"


async def test_a_home_page_behind_a_sign_in_says_which_address_to_give(employer, model):
    employer.pages["www.employer.example/"] = HOME + "login"
    visit = await new_plan().first_visit(await add())
    assert "add the site by that address" in visit.why and len(employer.asked) == 1


async def test_a_search_that_is_refused_is_not_learnt(employer, model):
    employer.pages["www.employer.example/search/welder"] = 429
    visit = await new_plan().first_visit(await add(HOME + "careers"))
    assert visit.kind == "not_learnt" and (await budget.waits(HOME)).seconds > 86_000


async def test_a_page_reaches_neither_this_computer_nor_a_second_tab(employer, monkeypatch):
    hosts = ["127.0.0.1", "localhost", "192.168.1.1", "100.100.1.1", "[::1]".strip("[]")]
    monkeypatch.undo()
    assert [await plain_browser.is_public(host) for host in hosts] == [False] * 5
    port = employer.server.server_address[1]
    monkeypatch.setattr(
        plain_browser, "_PUBLIC_ONLY", f"--host-resolver-rules=MAP * 127.0.0.1:{port}")

    async def is_public(host: str) -> bool:
        return host.endswith(".example")

    monkeypatch.setattr(plain_browser, "is_public", is_public)
    employer.pages["www.employer.example/"] = document(
        "<p>Welcome</p><iframe src='http://router.home/a'></iframe><img src='http://nas.home/b'>"
        "<script>window.open('http://other.example/c'); window.open('/d', '', 'noopener');"
        "fetch('http://printer.home/e', {mode: 'no-cors'})</script>")
    async with plain_browser.open_browser() as context:
        shown = await plain_browser.visit(context, HOME)
    assert "Welcome" in shown.html and employer.asked == ["www.employer.example/"]


@pytest.mark.parametrize("page, at_least", [
    (429, 86_000), (document("<p>Are you a robot?</p>"), 600)])
async def test_a_site_that_objects_is_left_alone_and_keeps_what_was_learnt(
    employer, model, clock, page, at_least
):
    plan, source_id = new_plan(), await add(HOME + "careers")
    known = await plan.first_visit(source_id)
    employer.pages["www.employer.example/careers"] = page
    clock.pass_time(800)
    visit = await plan.first_visit(source_id)
    assert visit.kind == "not_learnt" and visit.why.startswith("The site refused the visit")
    asked = len(employer.asked)
    await plan.tick()
    wait = await budget.waits(HOME)
    assert wait.kind == "refused" and wait.seconds > at_least and len(employer.asked) == asked
    async with AsyncSessionLocal() as db:
        assert ways.visit_of((await db.get(JobSource, source_id)).config) == known


async def test_the_routes_say_what_is_known_and_when_to_come_back(employer, model, monkeypatch):
    plan, source_id = new_plan(), await add(HOME + "careers")
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(search_plan=plan)))
    async with AsyncSessionLocal() as db:
        assert [s.state for s in await routes.get_custom_sites(request, db)] == ["new"]
        seen = await routes.visit_custom_site(source_id, request, db, confirm=False)
        assert (seen.state, seen.way, seen.last_found, seen.problem) == (
            "learnt", "pages", 3, "")
        assert await routes.get_custom_sites(request, db) == [seen]
        monkeypatch.setattr(budget, "held", lambda row: budget.BudgetWait(
            row.host, budget._now() + timedelta(seconds=90), "the wait"))
        with pytest.raises(HTTPException) as refused:  # its budget: one visit every few minutes
            await routes.visit_custom_site(source_id, request, db, confirm=False)
        assert refused.value.status_code == 429 and int(refused.value.headers["Retry-After"]) > 80


async def test_a_feed_that_refuses_counts_as_one_refusal(employer, model, clock):
    employer.head = "<link rel=alternate type=application/rss+xml href='/feed/{}'>"
    employer.pages["www.employer.example/feed/welder"] = 429
    await new_plan().first_visit(await add(HOME + "careers"))
    async with AsyncSessionLocal() as db:
        (row,) = await db.scalars(select(HostBudget))
    assert row.block_count == 1 and employer.asked[-1].endswith("/feed/welder")


async def test_a_job_board_is_not_visited_as_a_site_of_its_own(monkeypatch):
    monkeypatch.setattr(plain_browser, "open_browser", AsyncMock(side_effect=AssertionError))
    visit = await new_plan().first_visit(await add("https://fr.linkedin.com/jobs/search?keywords=x"))
    assert "LinkedIn is a job board" in visit.why


@pytest.mark.parametrize("address, typed_at, template, again", [
    ("https://a.example/jobs?q=Lab+Welder&l=Lyon&f[x]=1&page=3&sid=9#top", None,
     "https://a.example/jobs?q={keyword}&l={place}&f%5Bx%5D=1",
     "https://a.example/jobs?q=C%2B%2B+%26+more&l=Saint+%C3%89tienne&f%5Bx%5D=1"),
    ("https://a.example/fr_FR/SearchJobs/lab%20welder/;jsessionid=A1", "https://a.example/fr_FR/",
     "https://a.example/fr_FR/SearchJobs/{keyword}/",
     "https://a.example/fr_FR/SearchJobs/C%2B%2B%20%26%20more/"),
    ("https://a.example/rss?q=(lab+welder)+AND+at:(Lyon)", None,
     "https://a.example/rss?q=%28{keyword}%29+AND+at%3A%28{place}%29",
     "https://a.example/rss?q=%28C%2B%2B+%26+more%29+AND+at%3A%28Saint+%C3%89tienne%29"),
    ("https://a.example/#/jobs/lab%20welder?in=Lyon", "https://a.example/#/jobs",
     "https://a.example/#/jobs/{keyword}?in={place}",
     "https://a.example/#/jobs/C%2B%2B%20%26%20more?in=Saint+%C3%89tienne"),
    # Not a search: the word is part of an address that was there before, or of another word.
    *((same, at, same, same) for same, at in (
        ("https://a.example/lab%20welder/careers", None),
        ("https://a.example/lab%20welder/careers", "https://a.example/lab%20welder/"),
        ("https://a.example/labwelders?q=lab+welders", "https://a.example/"))),
])
def test_the_words_of_the_owner_become_the_open_places_of_an_address(
    address, typed_at, template, again
):
    assert ways.template(address, Query("lab welder", "Lyon"), typed_at) == template
    assert ways.Pages(address=template).at(Query("C++ & more", "Saint Étienne")) == again


@pytest.mark.parametrize("start, words, place", [
    ("https://a.example/?q=robotics+engineer&l=Greece", "robotics engineer", "Greece"),
    ("https://a.example/engineer/jobs", "robotics engineer", "France"),
])
def test_the_first_search_is_the_one_that_the_address_holds(start, words, place):
    prefs = SimpleNamespace(
        keywords=["engineer", "robotics engineer", "welder"], places=["France", "Greece"])
    assert plan_module._first_query(start, prefs) == Query(words, place)


def test_without_a_place_the_search_is_made_everywhere():
    way = ways.Pages(address="https://a.example/jobs?q={keyword}&l={place}")
    assert way.at(Query("welder", "")) == "https://a.example/jobs?q=welder&l="


@pytest.mark.parametrize("text", [
    "", "<?xml version='1.0'?><error>gone</error>", '{"error": "gone"}',
    feed("welder").replace(HOME, "https://other.example/")])
def test_a_feed_that_broke_is_an_error_and_not_an_empty_result(text):
    with pytest.raises(Exception, match=r"feed|empty|Document"):
        feeds.read(text, HOME + "feed/welder", "employer", "The Employer")


def test_a_visit_stays_on_the_site():
    here = "https://careers.employer.example/jobs"
    assert plain_browser.same_site(here, "https://www.employer.example/job/1")
    for other in ("https://employer.example.evil.test/", "https://employer.example:8443/",
                  "file:///etc/passwd", "https://other.example/"):
        assert not plain_browser.same_site(here, other)
