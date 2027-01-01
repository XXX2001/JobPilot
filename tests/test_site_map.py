"""Site maps: invented pages only, no real site's markup."""

import json

import pytest
from pydantic import ValidationError

from backend.config import settings
from backend.scraping import site_map as sm


@pytest.fixture(autouse=True)
def isolate(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "jobpilot_data_dir", str(tmp_path))
    monkeypatch.setattr(sm, "_pause_until", {})


def _page(count=4, tag="article", hidden=False, duplicate=False):
    cards = []
    if hidden:
        cards.append(
            '<article aria-hidden="true" data-ref="job-9999">'
            "<h2>Hidden Job</h2>"
            '<span data-kind="company">Hidden Co</span>'
            '<span data-kind="place">Nowhere</span></article>'
        )
    for i in range(1, count + 1):
        job_id = 1001 if duplicate and i == 2 else 1000 + i
        cards.append(
            f'<{tag} data-ref="job-{job_id}">'
            f"<h2>Engineer {i}</h2>"
            f'<span data-kind="company">Company {i}</span>'
            f'<span data-kind="place">Paris</span>'
            f"</{tag}>"
        )
    return "<html><body><div>" + "".join(cards) + "</div></body></html>"


def _map_dict(tag="article", **overrides):
    data = {
        "card": f"//{tag}",
        "id": r"job-(\d+)",
        "title": ".//h2",
        "company": ".//span[@data-kind='company']",
        "place": ".//span[@data-kind='place']",
        "link": "https://example.com/jobs/{}",
    }
    data.update(overrides)
    return data


def test_read_cards_skips_hidden_and_duplicate_ids():
    sm.save("example.com", sm.SiteMap(**_map_dict()))
    jobs, _ = sm.read_saved(_page(hidden=True, duplicate=True), "example.com", "example")
    assert [job.external_id for job in jobs] == ["example-1001", "example-1003", "example-1004"]
    first = jobs[0]
    assert first.title == "Engineer 1"
    assert first.company == "Company 1"
    assert first.location == "Paris"
    assert first.url == first.apply_url == "https://example.com/jobs/1001"
    assert first.source_name == "example"


@pytest.mark.parametrize(
    "overrides",
    [
        {"card": "x" * 301},
        {"card": "//["},
        {"title": "//h2"},
        {"title": ".//*[document('x')]"},
        {"title": ".//div[ancestor::*/span]"},
        {"company": ".//span[id('x')]"},
        {"id": r"job-(\d+)-(\d+)"},
        {"id": r"job-\d+"},
        {"id": r"(job-\d+)+"},
        {"id": r"job-("},
        {"id": "x" * 121},
        {"link": "http://example.com/jobs/{}"},
        {"link": "https://example.com/jobs/"},
        {"link": "https://example.com/jobs/{}/{}"},
        {"link": "https://{}.example.com/jobs/1"},
        {"extra": "nope"},
    ],
)
def test_maps_that_must_be_refused(overrides):
    with pytest.raises(ValidationError):
        sm.SiteMap(**_map_dict(**overrides))


async def test_read_drafts_once_then_needs_no_model():
    calls = []

    async def ask(prompt):
        calls.append(prompt)
        return json.dumps(_map_dict())

    jobs, problem = await sm.read(_page(), "example.com", "example", ask)
    assert problem == ""
    assert len(jobs) == 4
    assert len(calls) == 1
    assert "<page>" in calls[0] and "</page>" in calls[0]
    assert sm.load("example.com") == sm.SiteMap(**_map_dict())

    jobs, problem = await sm.read(_page(), "example.com", "example", ask)
    assert problem == ""
    assert len(jobs) == 4
    assert len(calls) == 1


async def test_changed_page_is_repaired_and_old_map_kept_as_previous(tmp_path):
    answers = iter([json.dumps(_map_dict("article")), json.dumps(_map_dict("div"))])

    async def ask(prompt):
        return next(answers)

    jobs, problem = await sm.read(_page(tag="article"), "example.com", "example", ask)
    assert problem == "" and len(jobs) == 4

    jobs, problem = await sm.read(_page(tag="div"), "example.com", "example", ask)
    assert problem == "" and len(jobs) == 4
    stored = json.loads((tmp_path / "site_maps.json").read_text())
    assert stored["example.com"]["map"] == _map_dict("div")
    assert stored["example.com"]["previous"] == _map_dict("article")


async def test_failed_repair_returns_fault_and_leaves_file_unchanged(tmp_path):
    sm.save("example.com", sm.SiteMap(**_map_dict("article")))
    before = (tmp_path / "site_maps.json").read_bytes()
    calls = 0

    async def ask(prompt):
        nonlocal calls
        calls += 1
        return json.dumps(_map_dict("article"))  # still wrong for div cards

    jobs, problem = await sm.read(_page(tag="div"), "example.com", "example", ask)
    assert jobs == []
    assert problem == "Only 0 job cards were read."
    assert calls == 2
    # The next search of this site today does not ask the model again.
    assert (await sm.read(_page(tag="div"), "example.com", "example", ask))[0] == []
    assert calls == 2
    assert (tmp_path / "site_maps.json").read_bytes() == before


async def test_a_search_with_one_result_needs_no_repair():
    sm.save("example.com", sm.SiteMap(**_map_dict()))

    async def ask(prompt):
        raise AssertionError("no model is needed")

    jobs, problem = await sm.read(_page(count=1), "example.com", "example", ask)
    assert len(jobs) == 1 and problem == ""


def test_the_page_for_the_model_keeps_the_words_and_what_is_hidden():
    page = ("<div class=x data-ref='job-1001'><!-- c --> kept <script>no()</script> too"
            "<span></span> after<i aria-hidden=true>false job</i></div>")
    small = sm.reduced(page)
    assert "kept" in small and "too" in small and "after" in small and "no()" not in small
    assert "class" not in small and 'aria-hidden="true"' in small and "job-1001" in small


@pytest.mark.parametrize("pattern", [
    r"(\d{5})(?:a|a)*b", r"(?:\w{1,}){1,}!(\d+)", r"(.+)x", r"job-(\d+|a)",
])
def test_an_id_pattern_that_could_search_for_long_is_refused(pattern):
    with pytest.raises(ValueError, match="id"):
        sm.SiteMap.model_validate(_LINKEDIN | {"id": pattern})


def test_a_map_whose_links_open_no_posting_is_refused_on_a_site_that_is_read():
    page = "".join(f"<div data-job='{4200000000 + i}' id='ember{1000 + i}'><h3>J{i}</h3>"
                   f"<p>C</p><em>P</em></div>" for i in range(4))
    def problem(**changes):
        return sm.fault(page, sm.SiteMap.model_validate(_LINKEDIN | changes), "linkedin",
                        "www.linkedin.com")
    assert problem() == ""
    wrong = "The link or the id does not lead to a job of this site."
    assert problem(link="https://www.linkedin.com/jobs/search-results/?currentJobId={}") == wrong
    assert problem(id=r"^ember(\d+)$") == wrong


_LINKEDIN = {
    "card": "//div[@data-job]", "id": r"^(\d+)$", "title": ".//h3", "company": ".//p",
    "place": ".//em", "link": "https://www.linkedin.com/jobs/view/{}/",
}
