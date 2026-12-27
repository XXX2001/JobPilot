"""Lever public boards, using invented postings and no network."""

import json
from datetime import datetime
from pathlib import Path

import httpx
import pytest

from backend.scraping.deduplicator import better_link
from backend.scraping.sources import ADAPTERS, SourceError

FIXTURE = Path(__file__).parent / "fixtures" / "sources" / "lever.json"
CFG = {"slug": "fictional-robotics"}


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


async def test_etag_304():
    def handler(request):
        assert request.headers["if-none-match"] == 'W/"old"'
        return httpx.Response(304)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await ADAPTERS["lever"](client, CFG, 'W/"old"', None)
    assert result.not_modified and result.etag == 'W/"old"' and result.jobs == []


@pytest.mark.parametrize("response, kind", [
    (httpx.Response(200, text="<html>Blocked</html>", headers={"content-type": "text/html"}), "blocked"),
    (httpx.Response(200, json={"jobs": []}), "transient"),
    (httpx.Response(200, json=None), "transient"),
    (httpx.Response(200, content=b"invalid json"), "transient"),
])
async def test_bad_response(response, kind):
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: response)) as client:
        with pytest.raises(SourceError) as error:
            await ADAPTERS["lever"](client, CFG, None, None)
    assert error.value.kind == kind


async def test_unknown_region_never_requests():
    def handler(request):
        pytest.fail("unknown region must not request")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(SourceError) as error:
            await ADAPTERS["lever"](client, CFG | {"region": "unknown"}, None, None)
    assert error.value.kind == "transient"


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
