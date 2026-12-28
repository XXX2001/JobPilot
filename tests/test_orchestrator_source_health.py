"""Tests that ScrapingOrchestrator records per-source health correctly."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from backend.matching.filters import JobFilters
from backend.models.schemas import RawJob
from backend.scraping.orchestrator import ScrapingOrchestrator
from backend.scraping.source_health import SourceHealthTracker


def _raw_job(title="SWE", url="https://example.com/1"):
    return RawJob(title=title, company="ACME", url=url)


def _filters():
    return JobFilters(keywords=["python"], locations=[], remote_only=False)


def _mock_browser_source(name="linkedin"):
    src = MagicMock()
    src.name = name
    src.type = "browser"
    src.url = f"https://{name}.com/jobs"
    src.config = {}
    src.prompt_template = None
    return src


def _mock_lab_source(name="careers", url="https://careers.example.com"):
    src = MagicMock()
    src.name = name
    src.type = "lab_url"
    src.url = url
    src.config = {}
    src.prompt_template = None
    return src


class _DummyAdaptive:
    def __init__(self, jobs=None, raise_exc=None):
        self._jobs = jobs or []
        self._raise = raise_exc

    async def scrape_job_listings(self, **kwargs):  # noqa: ARG002
        if self._raise:
            raise self._raise
        return list(self._jobs)


class _DummyScrapling:
    def __init__(self, jobs=None, raise_exc=None):
        self._jobs = jobs or []
        self._raise = raise_exc
        self.calls: list[int] = []  # records page numbers

    async def scrape_job_listings(self, **kwargs):
        self.calls.append(int(kwargs.get("page", 1)))
        if self._raise:
            raise self._raise
        return list(self._jobs)


class _DummyDedup:
    def deduplicate(self, jobs):
        seen = set()
        out = []
        for j in jobs:
            if j.url not in seen:
                seen.add(j.url)
                out.append(j)
        return out


@pytest.mark.asyncio
async def test_parallel_source_ok_records_healthy():
    tracker = SourceHealthTracker()
    orch = ScrapingOrchestrator(
        adaptive_scraper=_DummyAdaptive(jobs=[_raw_job()]),
        deduplicator=_DummyDedup(),
        source_health=tracker,
    )
    await orch.scrape_batch(
        keywords=["python"],
        sources=[_mock_lab_source()],
    )
    snap = {s["source"]: s for s in tracker.snapshot()}
    assert snap["careers"]["status"] == "healthy"
    assert snap["careers"]["last_outcome"] == "ok"
    assert snap["careers"]["last_job_count"] == 1


@pytest.mark.asyncio
async def test_parallel_source_empty_records_degraded():
    tracker = SourceHealthTracker()
    orch = ScrapingOrchestrator(
        adaptive_scraper=_DummyAdaptive(jobs=[]),
        deduplicator=_DummyDedup(),
        source_health=tracker,
    )
    await orch.scrape_batch(
        keywords=["python"],
        sources=[_mock_lab_source()],
    )
    rec = tracker.get("careers")
    assert rec is not None
    assert rec.status() == "degraded"
    assert rec.last_outcome == "empty"


@pytest.mark.asyncio
async def test_parallel_source_error_records_error():
    tracker = SourceHealthTracker()
    orch = ScrapingOrchestrator(
        adaptive_scraper=_DummyAdaptive(raise_exc=RuntimeError("Site 500")),
        deduplicator=_DummyDedup(),
        source_health=tracker,
    )
    await orch.scrape_batch(
        keywords=["python"],
        sources=[_mock_lab_source()],
    )
    rec = tracker.get("careers")
    assert rec is not None
    assert rec.last_outcome == "error"
    assert rec.last_error and "Site 500" in rec.last_error


@pytest.mark.asyncio
async def test_a_paced_board_is_not_searched_by_the_batch_run():
    """The boards belong to the paced plan: no fetch and no browser agent from the run."""
    tracker = SourceHealthTracker()
    scrapling = _DummyScrapling(jobs=[_raw_job(url="https://l.example.com/1")])
    agent = MagicMock()
    orch = ScrapingOrchestrator(
        adaptive_scraper=agent,
        deduplicator=_DummyDedup(),
        scrapling_fetcher=scrapling,
        source_health=tracker,
    )
    jobs = await orch.scrape_batch(
        keywords=["python", "rust"],
        sources=[_mock_browser_source("linkedin"), _mock_browser_source("glassdoor")],
    )
    assert jobs == [] and scrapling.calls == [] and agent.method_calls == []
    assert tracker.get("linkedin") is None


@pytest.mark.asyncio
async def test_without_the_page_fetcher_a_board_is_not_searched_at_all():
    """A browser agent keeps no request budget, so it never stands in for the plan."""
    tracker = SourceHealthTracker()
    agent = _DummyAdaptive(jobs=[_raw_job(url="https://l.example.com/1")])
    orch = ScrapingOrchestrator(
        adaptive_scraper=agent, deduplicator=_DummyDedup(), source_health=tracker,
    )
    jobs = await orch.scrape_batch(
        keywords=["python", "rust"],
        sources=[_mock_browser_source("linkedin"), _mock_browser_source("indeed")],
    )
    assert jobs == [] and tracker.get("linkedin") is None and tracker.get("indeed") is None


@pytest.mark.asyncio
async def test_another_browser_source_is_searched_by_the_browser_agent():
    tracker = SourceHealthTracker()
    orch = ScrapingOrchestrator(
        adaptive_scraper=_DummyAdaptive(jobs=[_raw_job(url="https://l.example.com/1")]),
        deduplicator=_DummyDedup(),
        source_health=tracker,
    )
    await orch.scrape_batch(
        keywords=["python"],
        sources=[_mock_browser_source("other_board")],
    )
    rec = tracker.get("other_board")
    assert rec is not None
    assert rec.last_outcome == "ok"
    assert rec.last_job_count == 1


@pytest.mark.asyncio
async def test_browser_source_all_empty_records_empty():
    """The browser agent returns zero jobs but no exception → 'empty'."""
    tracker = SourceHealthTracker()
    orch = ScrapingOrchestrator(
        adaptive_scraper=_DummyAdaptive(jobs=[]),
        deduplicator=_DummyDedup(),
        source_health=tracker,
    )
    await orch.scrape_batch(
        keywords=["python"],
        sources=[_mock_browser_source("other_board")],
    )
    rec = tracker.get("other_board")
    assert rec is not None
    assert rec.last_outcome == "empty"
    assert rec.status() == "degraded"


@pytest.mark.asyncio
async def test_browser_agent_error_records_error():
    tracker = SourceHealthTracker()
    orch = ScrapingOrchestrator(
        adaptive_scraper=_DummyAdaptive(raise_exc=RuntimeError("403 blocked")),
        deduplicator=_DummyDedup(),
        source_health=tracker,
    )
    await orch.scrape_batch(
        keywords=["python"],
        sources=[_mock_browser_source("other_board")],
    )
    rec = tracker.get("other_board")
    assert rec is not None
    assert rec.last_outcome == "error"
    assert rec.last_error and "403 blocked" in rec.last_error


@pytest.mark.asyncio
async def test_lab_source_records_health():
    tracker = SourceHealthTracker()
    orch = ScrapingOrchestrator(
        adaptive_scraper=_DummyAdaptive(jobs=[_raw_job(url="https://lab.example.com/1")]),
        deduplicator=_DummyDedup(),
        source_health=tracker,
    )
    await orch.scrape_batch(
        keywords=["python"],
        sources=[_mock_lab_source()],
    )
    rec = tracker.get("careers")
    assert rec is not None
    assert rec.last_outcome == "ok"


@pytest.mark.asyncio
async def test_tracker_persists_across_runs():
    """Multiple consecutive scrapes accumulate history on the same tracker."""
    tracker = SourceHealthTracker()
    orch = ScrapingOrchestrator(
        adaptive_scraper=_DummyAdaptive(jobs=[]),
        deduplicator=_DummyDedup(),
        source_health=tracker,
    )
    for _ in range(3):
        await orch.scrape_batch(
            keywords=["python"],
            sources=[_mock_lab_source()],
        )
    rec = tracker.get("careers")
    assert rec is not None
    assert rec.total_attempts == 3
    assert rec.consecutive_failures == 3
    assert rec.status() == "down"


@pytest.mark.parametrize("site,allowed", [
    ("linkedin", False), ("indeed", False), ("welcome_to_the_jungle", False), ("glassdoor", True),
])
def test_the_search_keeps_no_second_sign_in_for_the_signed_in_sites(site, allowed):
    """Also when the site is switched on: its one session is in the JobPilot Chrome."""
    from backend.browser import choices
    from backend.scraping.adaptive_scraper import session_allowed

    choices.remember_sites(choices.SITES)
    assert session_allowed(site) is allowed
