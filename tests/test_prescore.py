"""The title rank orders matches whose posting has no text yet."""

from __future__ import annotations

import pytest

from backend.matching.filters import JobFilters
from backend.matching.matcher import JobMatcher
from backend.matching.prescore import title_fails
from backend.models.schemas import JobDetails

FILTERS = JobFilters(keywords=["robotics engineer", "ros"], locations=["Paris", "France"])
CV = "Skills: Python, C++, ROS, motion planning, control."


def rank(title: str, location: str = "", criteria: dict | None = None, cv: str = CV) -> float:
    matcher = JobMatcher(cv, FILTERS.keywords)
    return matcher.title_rank(JobDetails(title=title, company="x", location=location),
                              FILTERS, criteria)


def test_titles_get_an_order_where_the_score_is_flat():
    exact = rank("Robotics Engineer")
    with_skill = rank("Robotics Engineer - Python / C++")
    close = rank("Robotics Technician")
    other = rank("Python Developer")
    far = rank("Sales Manager")
    assert with_skill > exact > close > far
    assert exact > other > far
    assert far == 0.0


def test_the_place_the_owner_searches_in_counts():
    assert rank("Robotics Engineer", "Paris, Île-de-France, France") > rank(
        "Robotics Engineer", "Lyon, France")


def test_a_criterion_that_was_not_given_changes_nothing():
    assert rank("Robotics Engineer Intern") == rank("Robotics Engineer Intern", criteria={})
    assert rank("Senior Robotics Engineer", criteria={"contracts": ["CDI"]}) == rank(
        "Senior Robotics Engineer")


def test_stated_contract_and_level_move_the_rank():
    plain = rank("Robotics Engineer")
    wanted = {"contracts": ["CDI", "permanent"], "levels": ["junior", "confirmé"]}
    assert rank("Stage - Robotics Engineer", criteria=wanted) < plain
    assert rank("Robotics Engineer (CDI)", criteria=wanted) > plain
    assert rank("Lead Robotics Engineer", criteria=wanted) < plain
    assert rank("Junior Robotics Engineer", criteria=wanted) > plain
    assert rank("Robotics Engineer Internship",
                criteria={"contracts": ["stage de fin d'études"]}) > plain


def test_technician_title_follows_the_owner_answer():
    title = "Robotics Technician"
    assert rank(title, criteria={"technician_ok": False}) < rank(title)
    assert rank(title, criteria={"technician_ok": True}) == rank(title)


def test_rank_stays_in_range_and_needs_no_cv():
    assert 0.0 <= rank("ROS Robotics Engineer Python C++ Paris", "Paris") <= 100.0
    assert rank("Robotics Engineer", cv="") > rank("Accountant", cv="")


def test_a_title_fails_only_on_a_criterion_the_owner_gave():
    assert not title_fails("Robotics Technician", {})
    assert not title_fails("Robotics Technician", {"technician_ok": True})
    assert title_fails("Robotics Technician", {"technician_ok": False})
    assert title_fails("Stagiaire robotique", {"contracts": ["CDI"]})
    assert not title_fails("Stagiaire robotique", {"contracts": ["stage", "CDI"]})
    assert not title_fails("Stagiaire robotique", {"levels": ["junior"]})
    assert title_fails("Head of Robotics", {"levels": ["junior", "confirmé"]})
    assert not title_fails("Robotics Engineer", {"levels": ["junior"], "contracts": ["CDI"]})
    assert not title_fails("Robotics Engineer", None)


@pytest.mark.parametrize("title, criteria, fails", [
    ("Robotics Engineer (early-stage startup)", {"contracts": ["Permanent (CDI)"]}, False),
    ("Permanent Magnet Motor Engineer", {"contracts": ["Internship"]}, False),
    ("Lead-acid Battery Test Engineer", {"levels": ["Junior"]}, False),
    ("Robotics Technicians", {"technician_ok": False}, True),
    ("Robotics Internships 2027", {"contracts": ["CDI"]}, True),
    ("PFE - Ingénieur robotique", {"contracts": ["CDI"]}, True),
    ("Robotics Trainee", {"contracts": ["CDI"]}, True),
    ("Stage - Ingénieur robotique", {"contracts": ["CDI"]}, True),
    ("Lead Robotics Engineer", {"levels": ["Junior"]}, True),
])
def test_title_words_that_only_look_like_a_contract_or_a_level(title, criteria, fails):
    assert title_fails(title, criteria) is fails
