"""The boards of Lever, Greenhouse, Ashby and SmartRecruiters. No network."""

from __future__ import annotations

import html
import json
from datetime import datetime
from pathlib import Path

import httpx
import pytest

from backend.scraping.deduplicator import better_link
from backend.scraping.sources import ADAPTERS, PollResult, SourceError

FIXTURES = Path(__file__).parent / "fixtures" / "sources"
FIXTURE = FIXTURES / "lever.json"
CFG = {"slug": "fictional-robotics"}
SYSTEMS = ("ashby", "greenhouse", "lever", "smartrecruiters")


async def poll(name, answer, cfg=CFG, etag=None) -> PollResult:
    """*answer*: a response, or what makes one (or fails) for the request."""
    handler = answer if callable(answer) else lambda request: answer
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        return await ADAPTERS[name](client, cfg, etag, None)


@pytest.mark.parametrize("name, slug, file, url, ids, dates, job", [
    (
        "greenhouse", "mirakl", "greenhouse_mirakl.json",
        "https://boards-api.greenhouse.io/v1/boards/mirakl/jobs?content=true",
        ["5589254004", "6233307004", "6212914004"],
        # first_published 2025-07-15T10:20:22-04:00 -> naive UTC
        [datetime(2025, 7, 15, 14, 20, 22), datetime(2026, 10, 23, 15, 22, 52),
         datetime(2026, 10, 1, 14, 10, 42)],
        ("Brand Design Intern or Apprentice", "Mirakl", "Paris, France",
         "https://job-boards.greenhouse.io/mirakl/jobs/6212914004"),
    ),
    (
        "ashby", "alan", "ashby_alan.json", "https://api.ashbyhq.com/posting-api/job-board/alan",
        ["40f9c790-bdae-4329-b292-6151862c4b4c", "d457e0f1-2418-4759-b4ed-e41fdff50bf0",
         "a5973d82-d4f2-48f8-8c96-70de49f14c9b"],
        [datetime(2026, 9, 9, 13, 17, 5, 420000), datetime(2026, 8, 3, 8, 33, 52, 99000), None],
        None,
    ),
    (
        "smartrecruiters", "Ubisoft2", "smartrecruiters_ubisoft2.json",
        "https://api.smartrecruiters.com/v1/companies/Ubisoft2/postings?limit=100",
        ["744000161565892", "744000161531273", "744000161524819"],
        [datetime(2026, 11, 13, 19, 51, 33, 734000), None,
         datetime(2026, 11, 13, 15, 58, 49, 344000)],
        ("Prompt Specialist", "Ubisoft", "Montreal, QC, Canada",
         "https://jobs.smartrecruiters.com/Ubisoft2/744000161524819"),
    ),
])
async def test_a_real_board_is_read(name, slug, file, url, ids, dates, job):
    seen: list[httpx.Request] = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, content=(FIXTURES / file).read_bytes(), headers={
            "content-type": "application/json", "etag": 'W/"fresh"'})

    result = await poll(name, handler, {"slug": slug})
    assert [str(request.url) for request in seen] == [url]  # one page only
    assert "if-none-match" not in seen[0].headers
    assert result.etag == 'W/"fresh"' and not result.not_modified
    assert [found.external_id for found in result.jobs] == ids
    assert all(found.posted_at == date for found, date in zip(result.jobs, dates, strict=True) if date)
    assert {found.source_name for found in result.jobs} == {name}
    if job:
        last = result.jobs[2]
        assert (last.title, last.company, last.location, last.url) == job
        assert last.apply_url == last.url
    if name == "greenhouse":  # entity-escaped HTML in the API, plain markdown here
        assert "About Mirakl" in last.description
        assert not any(mark in last.description for mark in ("&lt;", "<div", "<p>"))
    if name == "ashby":
        second = result.jobs[1]
        assert second.company == "alan"  # the board API carries no company name
        assert second.location == "Paris, France"
        assert second.url == f"https://jobs.ashbyhq.com/alan/{ids[1]}"
        assert second.apply_url == second.url + "/application"
        assert len(second.description) > 1000 and "<p" not in second.description
    if name == "smartrecruiters":
        assert last.description == ""  # the list has none


@pytest.mark.parametrize("total, truncated", [(288, True), (100, False), (None, False)])
async def test_a_board_with_more_postings_than_it_shows_is_marked(total, truncated):
    answer = httpx.Response(200, json={"content": [], "totalFound": total})
    assert (await poll("smartrecruiters", answer)).truncated is truncated


async def test_lever_keeps_apply_url_and_text():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json=json.loads(FIXTURE.read_text()), headers={"etag": 'W/"new"'})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await ADAPTERS["lever"](client, CFG, None, None)
    job = result.jobs[0]
    assert job.external_id == "invented-posting-1"
    assert job.title == "Robotics Engineer"
    assert job.company == "fictional-robotics"
    assert job.location == "Paris" and job.country == "FR"
    assert job.source_name == "lever"
    assert job.apply_url == job.url + "/apply"
    assert job.description == (
        "Build helpful robots.\n\nResponsibilities\n\n- Design controls\n- Test robots\n\n"
        "Invented team, open to new ideas."
    )
    assert result.etag == 'W/"new"' and not result.truncated
    assert str(seen[0].url) == "https://api.lever.co/v0/postings/fictional-robotics?mode=json"


async def test_eu_board_uses_eu_host():
    def handler(request):
        assert str(request.url) == "https://api.eu.lever.co/v0/postings/fictional-robotics?mode=json"
        return httpx.Response(200, json=[])

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        await ADAPTERS["lever"](client, CFG | {"region": "eu"}, None, None)


@pytest.mark.parametrize("value, expected", [
    (1794655505123, datetime(2026, 11, 14, 11, 25, 5, 123000)),
    (0, datetime(1970, 1, 1)), (None, None), (True, None), (False, None),
    ("1794655505123", None), (1.5, None), (10**30, None), (-(10**30), None),
])
async def test_date_in_milliseconds(value, expected):
    item = json.loads(FIXTURE.read_text())[0] | {"createdAt": value, "applyUrl": None, "country": None}
    async with httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, json=[item])
    )) as client:
        result = await ADAPTERS["lever"](client, CFG, None, None)
    assert result.jobs[0].posted_at == expected
    assert result.jobs[0].apply_url == result.jobs[0].url
    assert result.jobs[0].country == ""


@pytest.mark.parametrize("name", SYSTEMS)
async def test_the_etag_goes_back_verbatim(name):
    def handler(request):
        assert request.headers["if-none-match"] == 'W/"old"'
        return httpx.Response(304)

    result = await poll(name, handler, etag='W/"old"')
    assert result == PollResult(not_modified=True, etag='W/"old"')


def _html(status: int) -> httpx.Response:
    return httpx.Response(status, text="<html>Blocked</html>", headers={"content-type": "text/html"})


def _down(request):
    raise httpx.ConnectTimeout("timed out", request=request)


@pytest.mark.parametrize("name", SYSTEMS)
@pytest.mark.parametrize("answer, kind", [
    (_html(403), "blocked"),
    (_html(200), "blocked"),  # a challenge page
    (_down, "transient"),
    (httpx.Response(200, json={"unexpected": True}), "transient"),  # never an empty success
    (httpx.Response(200, json=None), "transient"),
    (httpx.Response(200, content=b"invalid json"), "transient"),
], ids=["403", "challenge", "down", "shape", "null", "no json"])
async def test_a_bad_answer_is_an_error(name, answer, kind):
    with pytest.raises(SourceError) as error:
        await poll(name, answer)
    assert error.value.kind == kind


@pytest.mark.parametrize("status, kind", [
    (401, "auth"), (429, "blocked"), (999, "blocked"), (500, "transient"), (404, "transient"),
])
async def test_status_codes(status, kind):
    with pytest.raises(SourceError) as error:
        await poll("greenhouse", httpx.Response(status, json={"error": "x"}))
    assert error.value.kind == kind


async def test_unknown_region_never_requests():
    with pytest.raises(SourceError, match="region"):
        await poll("lever", lambda request: pytest.fail("no request"), CFG | {"region": "unknown"})


@pytest.mark.parametrize("name, title, wrap", [
    ("ashby", "title", lambda items: {"jobs": items}),
    ("greenhouse", "title", lambda items: {"jobs": items}),
    ("lever", "text", list),
    ("smartrecruiters", "name", lambda items: {"content": items}),
])
async def test_items_without_an_id_or_a_title_are_skipped(name, title, wrap):
    items = [{title: "No id"}, {"id": 7}, {"id": 8, title: "Kept"}, "junk"]
    (job,) = (await poll(name, httpx.Response(200, json=wrap(items)))).jobs
    assert (job.external_id, job.company, job.posted_at) == ("8", "fictional-robotics", None)


async def test_hidden_text_of_a_description_is_left_out():
    content = html.escape(
        '<p>Visible requirements</p><div hidden>Hidden words<span hidden>Child</span></div>'
        '<p style="DISPLAY: none !important">Hidden more</p>')
    answer = httpx.Response(200, json={"jobs": [{"id": 1, "title": "Engineer", "content": content}]})
    assert (await poll("greenhouse", answer)).jobs[0].description == "Visible requirements"


async def test_a_slug_cannot_leave_its_path_segment():
    def handler(request):
        assert request.url.raw_path == b"/v1/boards/a%2F..%2Fb%3Fx%3D1/jobs?content=true"
        return httpx.Response(200, json={"jobs": []})

    await poll("greenhouse", handler, {"slug": "a/../b?x=1"})


def test_lever_upgrades_aggregator_link():
    assert better_link("https://www.indeed.com/viewjob?jk=invented", "https://example.test/apply", "lever")
    assert not better_link("https://example.test/apply", "https://jobs.lever.co/fictional-robotics/1", "lever")


async def test_every_location_and_the_salary_are_kept():
    base = json.loads(FIXTURE.read_text())[0]
    several = base | {
        "country": "DE",
        "categories": {"location": "Berlin", "allLocations": ["Berlin", "Paris"]},
        "salaryRange": {"currency": "EUR", "interval": "per-year-salary", "min": 55000, "max": 65000},
        "salaryDescriptionPlain": "Invented bonus.",
    }
    hourly = base | {"salaryRange": {"currency": "EUR", "interval": "per-hour-wage", "min": 20.5}}
    async with httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, json=[several, hourly])
    )) as client:
        first, second = (await ADAPTERS["lever"](client, CFG, None, None)).jobs
    assert first.location == "Berlin, Paris"
    assert first.country == ""  # DE would hide the Paris opening
    assert (first.salary_min, first.salary_max) == (55000, 65000)
    assert first.salary_text == "55000-65000 EUR per-year-salary"
    assert "Invented bonus." in first.description
    assert second.salary_text == "20.5 EUR per-hour-wage" and second.salary_min is None


def test_lever_is_polled_like_the_other_boards():
    from backend.monitor.poller import DEFAULT_INTERVAL_S

    assert DEFAULT_INTERVAL_S["lever"] == DEFAULT_INTERVAL_S["greenhouse"]
