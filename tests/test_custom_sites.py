"""The search of the owner's own sites. Only the browser agent itself is replaced."""

from __future__ import annotations

import json

import pytest

from backend.browser import saved_sessions
from backend.config import settings
from backend.matching.filters import JobFilters
from backend.matching.prefs import SearchPrefs
from backend.models.job import JobSource
from backend.scraping import budget, custom_sites
from backend.scraping.json_utils import extract_json_from_text, parse_jobs_from_json
from backend.scraping.scrapling_fetcher import SiteBlocked
from backend.scraping.source_health import SourceHealthTracker

JOB = {"title": "ML Engineer", "company": "Lab", "url": "https://lab.test/1"}
PREFS = SearchPrefs(filters=JobFilters(keywords=["robotics"], locations=["Lyon"]), max_results=7)


def site(name: str, **fields: str) -> JobSource:
    return JobSource(name=name, type="custom", url=f"https://{name}.test/jobs", **fields)


@pytest.fixture
def agent(monkeypatch):
    """Answers per site address: a text, or an exception. A list is used up one by one."""
    answers, prompts = {}, []

    async def ask(prompt: str) -> str:
        prompts.append(prompt)
        queue = next(queue for name, queue in answers.items() if f"{name}.test" in prompt)
        answer = queue.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(custom_sites, "_ask_agent", ask)
    monkeypatch.setattr(custom_sites, "RETRY_AFTER_S", 0)
    return answers, prompts


async def test_every_site_is_searched_and_a_failure_stops_only_its_own_site(agent):
    answers, prompts = agent
    answers |= {
        "good": [f"Here they are:\n```json\n{json.dumps([JOB])}\n```"],
        "empty": ["[]"],
        "silent": [""],  # browser-use records its own errors and returns no answer
        "down": [OSError("no page"), OSError("no page")],
        "flaky": [OSError("once"), json.dumps([JOB])],
    }
    health = SourceHealthTracker()
    found = await custom_sites.search_all([site(name) for name in answers], PREFS, health)

    assert {s.name: [job.title for job in jobs] for s, jobs in found} == {
        "good": ["ML Engineer"], "empty": [], "flaky": ["ML Engineer"]}
    assert {row.source: row.last_outcome for row in health.snapshot()} == {
        "good": "ok", "empty": "empty", "flaky": "ok", "silent": "error", "down": "error"}
    assert not any(answers.values())  # one retry after an exception, none after no answer
    assert found[0][1][0].country == ""  # no card said where the jobs are
    assert "https://good.test/jobs" in prompts[0] and "up to 7" in prompts[0]


async def test_a_site_that_objects_gets_no_second_run_and_is_left_alone(agent):
    answers, prompts = agent
    answers |= {"closed": [SiteBlocked("the site showed a check page")], "other": ["[]"]}
    health = SourceHealthTracker()
    for _ in range(2):
        await custom_sites.search_all([site("closed")], PREFS, health)
    assert len(prompts) == 1
    assert (await budget.waits("https://closed.test/jobs")).kind == "refused"
    assert "a check page" in health.snapshot()[0].last_error
    assert await custom_sites.search_site(site("other"), PREFS) == []  # its own budget


async def test_a_prompt_of_the_owner_with_unknown_fields_is_sent_as_it_is(agent):
    answers, prompts = agent
    answers["own"] = ["[]"]
    prompt = "Open own.test and read {this}"
    await custom_sites.search_site(site("own", prompt_template=prompt), PREFS)
    assert prompts == [prompt]


@pytest.mark.parametrize("text, found", [
    ("", None), ("no JSON {here", None), ('[{"a": 1}]', [{"a": 1}]),
    ('Done.\n```json\n[{"a": 1}]\n```', [{"a": 1}]),
    ('[{"a": 1}, {"b": "cut', None),  # a part is not taken for the whole list
    ('Found jobs (see [LinkedIn](https://x.test)):\n```json\n[{"a": 1}]\n```', [{"a": 1}]),
    ('I found [2 jobs] on the page: {"jobs": [{"a": 1}]}', {"jobs": [{"a": 1}]}),
    ('Use {url} then [{"a": 1}]', [{"a": 1}]), ("None here: []", []),
])
def test_the_job_list_is_found_in_the_answer(text, found):
    assert extract_json_from_text(text) == found


def test_a_job_with_a_link_that_is_none_does_not_cost_the_others():
    jobs = parse_jobs_from_json([{"title": "A", "url": "//[x"}, {"title": "B"}], "https://a.test/")
    assert [job.title for job in jobs] == ["B"]


def test_a_saved_sign_in_is_found_in_both_places(monkeypatch, tmp_path):
    monkeypatch.setattr(saved_sessions, "settings",
                        settings.model_copy(update={"jobpilot_data_dir": str(tmp_path)}))
    for path in ("browser_profiles/glassdoor/state.json", "browser_sessions/glassdoor_state.json"):
        assert not saved_sessions.has_session("glassdoor")
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text("{}")
        assert saved_sessions.has_session("glassdoor")
        (tmp_path / path).unlink()
