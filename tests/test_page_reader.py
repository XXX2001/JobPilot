"""The signed-out reader of the boards: addresses, the text for the model, refusals."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from scrapling.fetchers import Fetcher

from backend.defaults import MAX_SCRAPLING_CONTENT_CHARS
from backend.scraping import scrapling_fetcher
from backend.scraping.known_sites import SITES, Query
from backend.scraping.scrapling_fetcher import ScraplingFetcher, page_text


@pytest.mark.parametrize("site, query, url", [
    ("linkedin", Query("robot arm", "Paris"),
     "https://www.linkedin.com/jobs/search/?keywords=robot+arm&location=Paris"),
    ("linkedin", Query("x", max_age_days=7, page=3),
     "https://www.linkedin.com/jobs/search/?keywords=x&f_TPR=r604800&sortBy=DD&start=50"),
    ("indeed", Query("x", "Gent", "be", 3, 2), "https://be.indeed.com/jobs?q=x&l=Gent&fromage=3&start=10"),
    ("indeed", Query("x", country="xx"), "https://xx.indeed.com/jobs?q=x&l="),
    ("indeed", Query("x", "Den Haag", "nl"), "https://indeed.nl/jobs?q=x&l=Den+Haag"),
    ("google_jobs", Query("x", "Lyon"), "https://www.google.fr/search?q=x+emplois+Lyon&udm=8"),
    ("google_jobs", Query("x", country="xx", max_age_days=7, page=2),
     "https://www.google.com/search?q=x+emplois&udm=8&chips=date_posted:week"),
    ("welcome_to_the_jungle", Query("x", country="be", page=2),
     "https://www.welcometothejungle.com/en/jobs?query=x"
     "&refinementList[offices.country_reference_code][0]=BE&page=2"),
    ("glassdoor", Query("x", page=2),
     "https://www.glassdoor.fr/Emploi/emplois_IP2.htm?suggestChosen=false&clickSource=searchBtn"
     "&typedKeyword=x&locT=N&locId=0&jobType=all"),
])
def test_the_search_address_of_each_board(site, query, url):
    assert SITES[site].signed_out.address(query) == url


def test_the_signed_in_search_of_linkedin_needs_a_place_that_it_knows():
    search = SITES["linkedin"].signed_in
    assert search.address(Query("r&d", "France ", page=2)) == (
        "https://www.linkedin.com/jobs/search-results/?keywords=r%26d&geoId=105015875"
        "&f_TPR=r604800&sortBy=DD&start=25")
    assert search.address(Query("x", "Atlantis")) == ""


def test_the_model_gets_the_results_block_with_links_and_without_noise():
    text = page_text("""<html><body><nav>Menu</nav><div id="search"><script>x()</script>
        <div data-share-url="https://google.test/job/1">Data Analyst</div>
        <a href="https://example.test/2" data-share-url="https://google.test/2">Robotics</a>
        </div><footer>Legal</footer></body></html>""", "google_jobs")
    assert "[Data Analyst](https://google.test/job/1)" in text
    assert "[Robotics](https://example.test/2)" in text
    assert not any(word in text for word in ("Menu", "Legal", "x()"))


def test_the_text_for_the_model_has_a_limit():
    assert len(page_text("<p>" + "word " * 100_000 + "</p>")) == MAX_SCRAPLING_CONTENT_CHARS


def answer(monkeypatch, status=200, url="https://example.com/jobs", html="<p>Jobs</p>") -> MagicMock:
    get = MagicMock(return_value=SimpleNamespace(status=status, url=url, html_content=html))
    monkeypatch.setattr(Fetcher, "get", get)
    return get


REFUSALS = (
    [(status, "https://example.com/search", "<title>Jobs</title>") for status in (400, 403, 429, 503, 999)]
    + [(200, "https://example.com" + path, "<title>Jobs</title>")
       for path in ("/sorry/index", "/authwall", "/checkpoint/challenge", "/uas/login", "/signin")]
    + [(200, "https://example.com/search", f"<TITLE>\n{title}</TITLE>")
       for title in ("Just a moment...", "Attention Required! | Cloudflare", "Security Check - Example",
                     "Un instant&hellip;", "Vérification de sécurité", "Einen Moment…")]
    + [(200, "https://www.google.com/search", '<a href="/httpservice/retry/enablejs">Enable JS</a>')]
)


@pytest.mark.parametrize("status, url, html", REFUSALS)
async def test_a_refusal_is_reported_after_one_plain_request(monkeypatch, status, url, html):
    get = answer(monkeypatch, status, url, html)
    with pytest.raises(scrapling_fetcher.SiteBlocked) as caught:
        await ScraplingFetcher(MagicMock()).fetch_page("https://example.com/jobs?private=query")
    host = "www.google.com" if "google.com" in url else "example.com"
    assert str(caught.value) == f"{host} refused the plain request (HTTP {status})"
    get.assert_called_once_with(
        "https://example.com/jobs?private=query", stealthy_headers=False, retries=1)


@pytest.mark.parametrize("status, html", [
    (200, "<title>Jobs</title><p>The role includes a security check.</p>"),
    (404, "<title>Not found</title>"),
    (200, "<a href='/httpservice/retry/enablejs'>JS</a><div id='rso'>Jobs</div>"),
    (200, "<title>Security Check Officer | Careers</title>"),
])
async def test_other_pages_are_no_refusal(monkeypatch, status, html):
    answer(monkeypatch, status, "https://example.com/login-specialist", html)
    assert await ScraplingFetcher(MagicMock()).fetch_page("https://example.com/jobs") == html


async def test_a_network_error_reaches_the_caller_after_one_request(monkeypatch):
    get = MagicMock(side_effect=OSError("connection failed"))
    monkeypatch.setattr(Fetcher, "get", get)
    with pytest.raises(OSError, match="connection failed"):
        await ScraplingFetcher(MagicMock()).fetch_page("https://example.com/jobs")
    get.assert_called_once()


async def test_an_answer_without_a_job_list_is_an_error_and_an_empty_list_is_not():
    model = MagicMock(generate_text=AsyncMock(side_effect=["[]", "I cannot read this page."]))
    fetcher = ScraplingFetcher(model)
    assert await fetcher.read_listing("<p>Jobs</p>") == []
    with pytest.raises(RuntimeError, match="holds no job list"):
        await fetcher.read_listing("<p>Jobs</p>")
