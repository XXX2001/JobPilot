# pyright: reportUnknownMemberType=false, reportUnknownVariableType=false
# pyright: reportUnknownArgumentType=false
# browser-use types its agent in part.
"""Search the owner's own sites: one run of the browser agent per site, all at once.

The job boards are not searched here: ``plan.py`` sends their searches one by one, inside each
site's request budget.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta

from browser_use import Agent, Browser

from backend.config import settings
from backend.llm.factory import make_browser_llm
from backend.matching.prefs import SearchPrefs
from backend.models.job import JobSource
from backend.models.schemas import RawJob
from backend.scraping.json_utils import extract_json_from_text, parse_jobs_from_json
from backend.scraping.site_prompts import CUSTOM_SITE_PROMPT, country_of
from backend.scraping.source_health import SourceHealthTracker
from backend.utils.browser_path import get_chromium_executable
from backend.utils.time import naive_utc_now

logger = logging.getLogger(__name__)

RETRY_AFTER_S = 2.0
RUN_TIMEOUT_S = 180


def _prompt(source: JobSource, prefs: SearchPrefs) -> str:
    template = source.prompt_template or CUSTOM_SITE_PROMPT
    place = prefs.places[0]
    try:
        return template.format(
            url=source.url, keywords=", ".join(prefs.keywords), location=place,
            country_code=country_of(place), max_jobs=prefs.max_results,
        )
    except (KeyError, IndexError, ValueError):
        logger.warning("The prompt of source %s has unknown fields; sent as it is", source.name)
        return template


async def _ask_agent(prompt: str) -> str:
    """One run of the browser agent in a browser of its own. Returns its final answer."""
    browser = Browser(
        headless=settings.jobpilot_scraper_headless, user_data_dir=None,
        executable_path=get_chromium_executable(),
    )
    try:
        agent = Agent(task=prompt, llm=make_browser_llm(), browser=browser)
        history = await asyncio.wait_for(agent.run(), timeout=RUN_TIMEOUT_S)
    finally:
        try:
            await browser.stop()
        except Exception as exc:  # noqa: BLE001 - the answer is there already
            logger.warning("The agent's browser did not close: %s", exc)
    return history.final_result() or ""


async def search_site(source: JobSource, prefs: SearchPrefs) -> list[RawJob]:
    """The jobs on one site. Raises when the agent failed twice or gave no answer."""
    prompt = _prompt(source, prefs)
    try:
        answer = await _ask_agent(prompt)
    except Exception as exc:  # noqa: BLE001 - a second failure is raised
        logger.warning("Browser agent failed for %s, tried again: %s", source.name, exc)
        await asyncio.sleep(RETRY_AFTER_S)
        answer = await _ask_agent(prompt)
    if not answer:
        # browser-use records its own errors and returns no answer: not retried.
        raise RuntimeError(f"The browser agent gave no answer for {source.url}")
    return parse_jobs_from_json(
        extract_json_from_text(answer), source_url=source.url or "", source_name="browser")


async def search_all(
    sources: list[JobSource], prefs: SearchPrefs, health: SourceHealthTracker
) -> list[tuple[JobSource, list[RawJob]]]:
    """Every site's jobs inside the age limit. A site that fails is recorded, the others go on."""
    answers = await asyncio.gather(
        *(search_site(source, prefs) for source in sources), return_exceptions=True)
    found: list[tuple[JobSource, list[RawJob]]] = []
    for source, answer in zip(sources, answers, strict=True):
        if isinstance(answer, BaseException):
            logger.warning("Custom site %s failed: %s", source.name, answer)
            health.record(source.name, outcome="error", error=str(answer))
            continue
        health.record(source.name, outcome="ok" if answer else "empty", job_count=len(answer))
        for job in answer:
            job.country = job.country or country_of(prefs.places[0])
        found.append((source, recent(answer, prefs.max_age_days)))
    return found


def recent(jobs: list[RawJob], max_age_days: int | None) -> list[RawJob]:
    """The jobs inside the owner's age limit. A job without a date stays."""
    if max_age_days is None:
        return jobs
    cutoff = naive_utc_now() - timedelta(days=max_age_days)
    return [j for j in jobs if j.posted_at is None or j.posted_at.replace(tzinfo=None) >= cutoff]
