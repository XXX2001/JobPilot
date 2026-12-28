"""Tests for Google Jobs scraping — URL building, selectors, prompt, and HTML cleaning."""

from __future__ import annotations

import inspect
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from backend.scraping import scrapling_fetcher
from backend.scraping.scrapling_fetcher import ScraplingFetcher
from backend.scraping.site_prompts import (
    EXTRACTION_PROMPTS,
    SITE_CONTENT_SELECTORS,
    SITE_PROMPTS,
    format_prompt,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_fetcher() -> ScraplingFetcher:
    """Create a ScraplingFetcher without a real LLM client (bypass __init__)."""
    fetcher = ScraplingFetcher.__new__(ScraplingFetcher)
    fetcher._llm = None  # type: ignore[assignment]
    fetcher._selector_miss_counts = {}
    return fetcher


# ---------------------------------------------------------------------------
# _build_search_url — Google Jobs
# ---------------------------------------------------------------------------


class TestBuildSearchUrlGoogleJobs:
    """Verify _build_search_url produces correct udm=8 URLs for Google Jobs."""

    def test_basic_french_url(self):
        fetcher = _make_fetcher()
        url = fetcher._build_search_url(
            base_url="https://www.google.fr/search",
            site="google_jobs",
            keywords=["food safety"],
            location="France",
            country_code="fr",
        )
        assert "www.google.fr" in url
        assert "&udm=8" in url
        assert "ibp=htl" not in url
        assert "emplois" in url

    def test_uses_udm8_not_ibp(self):
        fetcher = _make_fetcher()
        url = fetcher._build_search_url(
            base_url="https://www.google.com/search",
            site="google_jobs",
            keywords=["python developer"],
            location="Paris",
            country_code="fr",
        )
        assert "udm=8" in url
        assert "ibp" not in url

    def test_country_code_gb(self):
        fetcher = _make_fetcher()
        url = fetcher._build_search_url(
            base_url="https://www.google.co.uk/search",
            site="google_jobs",
            keywords=["data engineer"],
            location="London",
            country_code="gb",
        )
        assert "www.google.co.uk" in url
        assert "&udm=8" in url

    def test_country_code_us(self):
        fetcher = _make_fetcher()
        url = fetcher._build_search_url(
            base_url="https://www.google.com/search",
            site="google_jobs",
            keywords=["backend"],
            location="New York",
            country_code="us",
        )
        assert "www.google.com" in url
        assert "&udm=8" in url

    def test_country_code_de(self):
        fetcher = _make_fetcher()
        url = fetcher._build_search_url(
            base_url="https://www.google.de/search",
            site="google_jobs",
            keywords=["devops"],
            location="Berlin",
            country_code="de",
        )
        assert "www.google.de" in url
        assert "&udm=8" in url

    def test_unknown_country_falls_back_to_google_com(self):
        fetcher = _make_fetcher()
        url = fetcher._build_search_url(
            base_url="https://www.google.com/search",
            site="google_jobs",
            keywords=["analyst"],
            location="Tokyo",
            country_code="jp",
        )
        assert "www.google.com" in url
        assert "&udm=8" in url

    def test_empty_keywords_returns_jobs_query(self):
        fetcher = _make_fetcher()
        url = fetcher._build_search_url(
            base_url="https://www.google.fr/search",
            site="google_jobs",
            keywords=[],
            location="France",
            country_code="fr",
        )
        assert "q=jobs" in url
        assert "&udm=8" in url

    def test_multi_word_keywords_are_url_encoded(self):
        fetcher = _make_fetcher()
        url = fetcher._build_search_url(
            base_url="https://www.google.fr/search",
            site="google_jobs",
            keywords=["machine learning", "engineer"],
            location="Paris",
            country_code="fr",
        )
        # spaces should be encoded as +
        assert "+" in url
        assert "&udm=8" in url

    def test_default_country_code_is_fr(self):
        fetcher = _make_fetcher()
        url = fetcher._build_search_url(
            base_url="https://www.google.fr/search",
            site="google_jobs",
            keywords=["python"],
            location="Lyon",
            country_code="",
        )
        assert "www.google.fr" in url


# ---------------------------------------------------------------------------
# SITE_CONTENT_SELECTORS — Google Jobs
# ---------------------------------------------------------------------------


class TestGoogleJobsContentSelector:
    """Verify CSS selectors target the udm=8 page structure."""

    def test_selector_exists(self):
        assert "google_jobs" in SITE_CONTENT_SELECTORS

    def test_selector_does_not_use_old_horizon_class(self):
        sel = SITE_CONTENT_SELECTORS["google_jobs"]
        assert "gws-plugins-horizon-jobs" not in sel

    def test_selector_targets_search_containers(self):
        sel = SITE_CONTENT_SELECTORS["google_jobs"]
        # Should contain at least one of the known udm=8 containers
        assert any(s in sel for s in ["#search", "#rso", ".MjjYud"])


# ---------------------------------------------------------------------------
# SITE_PROMPTS — Google Jobs prompt template
# ---------------------------------------------------------------------------


class TestGoogleJobsPromptTemplate:
    """Verify the Tier 2 browser-use prompt references udm=8."""

    def test_prompt_contains_udm8(self):
        prompt = SITE_PROMPTS["google_jobs"]
        assert "udm=8" in prompt

    def test_prompt_does_not_contain_ibp(self):
        prompt = SITE_PROMPTS["google_jobs"]
        assert "ibp=htl;jobs" not in prompt

    def test_prompt_mentions_job_extraction(self):
        prompt = SITE_PROMPTS["google_jobs"]
        assert "extract" in prompt.lower() or "Extract" in prompt


# ---------------------------------------------------------------------------
# format_prompt — Google Jobs
# ---------------------------------------------------------------------------


class TestFormatPromptGoogleJobs:
    """Verify format_prompt substitutes variables correctly for google_jobs."""

    def test_substitutes_google_domain(self):
        result = format_prompt("google_jobs", country_code="fr", keywords="python", location="Paris")
        assert "www.google.fr" in result

    def test_substitutes_keywords(self):
        result = format_prompt("google_jobs", keywords="data science", location="Lyon")
        assert "data science" in result

    def test_substitutes_location(self):
        result = format_prompt("google_jobs", keywords="devops", location="Marseille")
        assert "Marseille" in result

    def test_contains_udm8(self):
        result = format_prompt("google_jobs", keywords="ml", location="Paris", country_code="fr")
        assert "udm=8" in result

    def test_gb_domain(self):
        result = format_prompt("google_jobs", country_code="gb", keywords="swe", location="London")
        assert "www.google.co.uk" in result


# ---------------------------------------------------------------------------
# EXTRACTION_PROMPTS — google_jobs or default
# ---------------------------------------------------------------------------


class TestExtractionPrompt:
    """Verify an extraction prompt exists and asks for JSON output."""

    def test_google_jobs_specific_prompt_exists(self):
        assert "google_jobs" in EXTRACTION_PROMPTS

    def test_extraction_prompt_requests_json(self):
        prompt = EXTRACTION_PROMPTS["google_jobs"]
        assert "json" in prompt.lower() or "JSON" in prompt

    def test_extraction_prompt_mentions_data_share_url(self):
        prompt = EXTRACTION_PROMPTS["google_jobs"]
        assert "data-share-url" in prompt


# ---------------------------------------------------------------------------
# _clean_html — scoping with new selectors
# ---------------------------------------------------------------------------


class TestCleanHtmlGoogleJobs:
    """Verify _clean_html scopes to the correct container for google_jobs."""

    def test_scopes_to_search_div(self):
        fetcher = _make_fetcher()
        html = """
        <html><body>
            <div id="search">
                <div class="job-card"><h3>Software Engineer</h3><span>ACME Corp</span></div>
                <div class="job-card"><h3>Data Analyst</h3><span>BigCo</span></div>
            </div>
            <footer>Unrelated footer content that should be removed</footer>
        </body></html>
        """
        result = fetcher._clean_html(html, site="google_jobs")
        assert "Software Engineer" in result
        assert "Data Analyst" in result

    def test_scopes_to_rso_div(self):
        fetcher = _make_fetcher()
        html = """
        <html><body>
            <nav>Navigation bar</nav>
            <div id="rso">
                <div><h3>DevOps Engineer</h3><span>CloudCo</span></div>
            </div>
        </body></html>
        """
        result = fetcher._clean_html(html, site="google_jobs")
        assert "DevOps Engineer" in result

    def test_removes_script_and_style_tags(self):
        fetcher = _make_fetcher()
        html = """
        <html><body>
            <div id="search">
                <script>var tracking = true;</script>
                <style>.hidden { display: none; }</style>
                <div><h3>ML Engineer</h3></div>
            </div>
        </body></html>
        """
        result = fetcher._clean_html(html, site="google_jobs")
        assert "ML Engineer" in result
        assert "tracking" not in result
        assert "display: none" not in result

    def test_fallback_when_no_selector_matches(self):
        fetcher = _make_fetcher()
        html = """
        <html><body>
            <div class="unexpected-structure">
                <h3>Backend Dev</h3>
            </div>
        </body></html>
        """
        result = fetcher._clean_html(html, site="google_jobs")
        # Should still return content (full page fallback)
        assert "Backend Dev" in result

    def test_empty_html_returns_empty(self):
        fetcher = _make_fetcher()
        result = fetcher._clean_html("", site="google_jobs")
        assert result == ""

    def test_truncates_large_content(self):
        fetcher = _make_fetcher()
        # Create HTML that will produce content larger than _MAX_CONTENT_CHARS
        big_content = "<div id='search'>" + "<p>Job listing data. </p>" * 5000 + "</div>"
        html = f"<html><body>{big_content}</body></html>"
        result = fetcher._clean_html(html, site="google_jobs")
        # Should be truncated to MAX_SCRAPLING_CONTENT_CHARS (50000) + some markdown overhead
        assert len(result) <= 55000

    def test_promotes_data_share_url_to_href(self):
        fetcher = _make_fetcher()
        html = """
        <html><body>
            <div id="rso">
                <div data-share-url="https://www.google.fr/search?ibp=htl;jobs&amp;q=devops&amp;htidocid=abc123">
                    <h3>DevOps Engineer</h3><span>CloudCo</span>
                </div>
            </div>
        </body></html>
        """
        result = fetcher._clean_html(html, site="google_jobs")
        assert "DevOps Engineer" in result
        # data-share-url should be promoted to href and survive markdown conversion
        assert "htidocid=abc123" in result

    def test_data_share_url_does_not_overwrite_existing_href(self):
        fetcher = _make_fetcher()
        html = """
        <html><body>
            <div id="rso">
                <a href="https://example.com/job/1"
                   data-share-url="https://www.google.fr/search?ibp=htl;jobs&amp;htidocid=xyz">
                    <h3>Data Analyst</h3>
                </a>
            </div>
        </body></html>
        """
        result = fetcher._clean_html(html, site="google_jobs")
        # Existing href should be kept, not overwritten by data-share-url
        assert "example.com/job/1" in result


def test_no_stealth_fetcher():
    source = inspect.getsource(scrapling_fetcher)
    assert "StealthyFetcher" not in source
    assert "_STEALTHY_SITES" not in source
    assert "storage_state" not in inspect.signature(ScraplingFetcher.fetch_page).parameters


_REFUSALS = (
    [(status, "https://example.com/search", "<title>Jobs</title>")
     for status in (400, 401, 403, 406, 429, 451, 500, 503, 999)]
    + [(200, "https://example.com" + path, "<title>Jobs</title>")
       for path in ("/sorry/index", "/authwall", "/authwall/login", "/checkpoint/challenge",
                    "/login", "/uas/login", "/signin")]
    + [(200, "https://example.com/search", f"<TITLE>\n{title}</TITLE>")
       for title in ("Just a moment...", "Attention Required! | Cloudflare", "ACCESS DENIED",
                     "Security Check - Example", "Unusual traffic", "Are you a robot?",
                     "Un instant…", "Un instant&hellip;", "Vérification de sécurité",
                     "Verify you are human", "Human Verification", "Pardon Our Interruption",
                     "Blocked - Example", "Einen Moment…")]
    + [(200, "https://www.google.com/search",
        '<a href="/httpservice/retry/enablejs">Enable JS</a>')]
)


@pytest.mark.parametrize("status, url, html", _REFUSALS)
async def test_plain_request_refusals(monkeypatch, status, url, html):
    from scrapling.fetchers import Fetcher

    get = MagicMock(return_value=SimpleNamespace(status=status, url=url, html_content=html))
    monkeypatch.setattr(Fetcher, "get", get)
    llm = MagicMock(generate_text=AsyncMock())
    fetcher = ScraplingFetcher(llm)
    with pytest.raises(scrapling_fetcher.SiteBlocked) as caught:
        await fetcher.scrape_job_listings("https://example.com/jobs?private=query", ["engineer"])
    host = "www.google.com" if "google.com" in url else "example.com"
    assert str(caught.value) == f"{host} refused the plain request (HTTP {status})"
    get.assert_called_once_with("https://example.com/jobs?private=query", stealthy_headers=False, retries=1)
    llm.generate_text.assert_not_awaited()


@pytest.mark.parametrize("status, html", [
    (200, "<title>Jobs</title><p>The role includes a security check.</p>"),
    (404, "<title>Not found</title>"),
    (410, "<title>Gone</title>"),
    (200, '<a href="/httpservice/retry/enablejs">JS</a><div id="search">Jobs</div>'),
    (200, '<a href="/httpservice/retry/enablejs">JS</a><div id="rso">Jobs</div>'),
    (200, "<a href='/httpservice/retry/enablejs'>JS</a><div id='rso'>Jobs</div>"),
])
async def test_plain_request_accepts_other_pages(monkeypatch, status, html):
    from scrapling.fetchers import Fetcher

    get = MagicMock(return_value=SimpleNamespace(
        status=status, url="https://www.google.com/search", html_content=html,
    ))
    monkeypatch.setattr(Fetcher, "get", get)
    page = await _make_fetcher().fetch_page("https://www.google.com/search", site="google_jobs")
    assert page == html
    get.assert_called_once_with("https://www.google.com/search", stealthy_headers=False, retries=1)


@pytest.mark.parametrize("url, title", [
    ("https://example.com/jobs/1", "Security Check Officer | Careers"),
    ("https://example.com/checkpoint-engineer", "Checkpoint Engineer"),
    ("https://example.com/login-specialist", "Human Verification Engineer | Careers"),
])
def test_an_ordinary_vacancy_is_not_a_refusal(url, title):
    assert not scrapling_fetcher._is_refusal(200, url, f"<title>{title}</title>")


async def test_other_fetch_errors_reach_the_caller(monkeypatch):
    from scrapling.fetchers import Fetcher

    get = MagicMock(side_effect=OSError("connection failed"))
    monkeypatch.setattr(Fetcher, "get", get)
    llm = MagicMock(generate_text=AsyncMock())
    with pytest.raises(OSError):
        await ScraplingFetcher(llm).scrape_job_listings("https://example.com/jobs", [])
    get.assert_called_once_with("https://example.com/jobs", stealthy_headers=False, retries=1)
    llm.generate_text.assert_not_awaited()


@pytest.mark.parametrize("answer, fails", [("I cannot read this page.", True), ("[]", False)])
async def test_an_answer_without_a_job_list_is_an_error(monkeypatch, answer, fails):
    from scrapling.fetchers import Fetcher

    page = SimpleNamespace(status=200, url="https://example.com/jobs", html_content="<p>Jobs</p>")
    monkeypatch.setattr(Fetcher, "get", MagicMock(return_value=page))
    fetcher = ScraplingFetcher(MagicMock(generate_text=AsyncMock(return_value=answer)))
    if fails:
        with pytest.raises(RuntimeError):
            await fetcher.scrape_job_listings("https://example.com/jobs", [])
    else:
        assert await fetcher.scrape_job_listings("https://example.com/jobs", []) == []
