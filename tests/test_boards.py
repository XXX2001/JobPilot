"""Board pages are read in code, from synthetic pages with the boards' class names."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from backend.scraping import boards
from backend.scraping.scrapling_fetcher import ScraplingFetcher

PAGES = Path(__file__).parent / "fixtures" / "boards"


def page(name: str) -> str:
    return (PAGES / name).read_text(encoding="utf-8")


def test_linkedin_cards_are_read_in_code():
    jobs = boards.read_cards("linkedin", page("linkedin_search.html"))
    assert [(j.external_id, j.title, j.company, j.location) for j in jobs] == [
        ("li-4100000001", "Robotics Software Engineer", "Example Robots",
         "Exampleville, Example Region, France"),
        ("li-4100000002", "Ingénieur Robotique (H/F)", "Sample Automation", "Sampletown, France"),
        ("li-4100000003", "Sales Manager & Partnerships", "Placeholder Trading", "Remote"),
    ]
    # The link is rebuilt from the ID: no tracking query, one address per posting.
    assert jobs[0].url == jobs[0].apply_url == "https://www.linkedin.com/jobs/view/4100000001/"
    assert jobs[0].posted_at is not None and jobs[2].posted_at is None
    assert all(j.description == "" for j in jobs)


def test_a_search_without_result_is_an_empty_list_not_an_unknown_page():
    assert boards.read_cards("linkedin", page("linkedin_search_empty.html")) == []


@pytest.mark.parametrize("html", ["", "<html><title>Jobs</title><p>Other layout</p></html>"])
def test_an_unknown_page_is_not_read_in_code(html):
    assert boards.read_cards("linkedin", html) is None
    assert boards.read_cards("indeed", page("linkedin_search.html")) is None


def test_linkedin_posting_is_read_in_code():
    text = boards.read_posting("linkedin", page("linkedin_posting.html"))
    assert text.startswith("**About the role**")
    assert "Three years of experience with ROS 2 and C++" in text
    assert "Seniority level: Mid-Senior level" in text and "Employment type: Full-time" in text
    assert "hidden tracking text" not in text and "window.x" not in text
    assert boards.read_posting("linkedin", "<p>No description block</p>") is None
    assert boards.read_posting(None, page("linkedin_posting.html")) is None


@pytest.mark.parametrize("url, site", [
    ("https://www.linkedin.com/jobs/view/1/", "linkedin"),
    ("https://fr.linkedin.com/jobs/view/x-1", "linkedin"),
    ("https://notlinkedin.com/jobs/view/1/", None),
    ("https://linkedin.com.example.org/jobs/view/1/", None),
    ("not a url", None),
])
def test_site_of(url, site):
    assert boards.site_of(url) == site


async def test_a_known_page_asks_no_model_and_an_unknown_one_asks_once():
    llm = MagicMock(generate_text=AsyncMock(return_value='[{"title": "Welder", "company": "Forge",'
                                            ' "apply_url": "https://example.com/j/1"}]'))
    fetcher = ScraplingFetcher(llm)
    jobs = await fetcher.read_listing(page("linkedin_search.html"), site="linkedin")
    assert len(jobs) == 3
    assert await fetcher.read_posting(page("linkedin_posting.html"), "linkedin")
    llm.generate_text.assert_not_awaited()

    jobs = await fetcher.read_listing("<html><body><p>Welder at Forge</p></body></html>",
                                      site="linkedin", url="https://example.com/s")
    assert [j.title for j in jobs] == ["Welder"]
    llm.generate_text.assert_awaited_once()


WALL = (
    "<html><head><title>Sign Up | LinkedIn</title></head><body><main><h1>Join LinkedIn</h1>"
    "<form action='/uas/login-submit'><input name='session_key'>"
    "<input name='session_password' type='password'><button>Sign in</button></form>"
    "</main></body></html>"
)


def test_a_sign_in_page_in_place_of_the_content_is_a_wall():
    assert boards.is_wall("linkedin", "search", WALL)
    assert boards.is_wall("linkedin", "enrich", WALL)
    # A real page can carry a sign-in form: the content decides.
    form = "<form><input type='password' name='session_password'></form>"
    listing, posting = page("linkedin_search.html"), page("linkedin_posting.html")
    assert not boards.is_wall("linkedin", "search", listing + form)
    assert not boards.is_wall("linkedin", "enrich", posting + form)
    # A page whose class names changed but that still links to postings goes to the model.
    renamed = "<ul><li><a href='https://www.linkedin.com/jobs/view/1/'>Job</a></li></ul>" + form
    assert not boards.is_wall("linkedin", "search", renamed)
    assert not boards.is_wall("linkedin", "enrich", '{"@type":"JobPosting"}' + form)
    # No sign-in form, or a site without a code reader: not a wall.
    assert not boards.is_wall("linkedin", "search", "<html><p>a new layout</p></html>")
    assert not boards.is_wall("indeed", "search", WALL) and not boards.is_wall("", "search", WALL)
