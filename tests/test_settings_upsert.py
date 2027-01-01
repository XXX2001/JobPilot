"""Saving the profile and the search settings: what is not sent stays as it was."""

from __future__ import annotations

import pytest

SEARCH, PROFILE = "/api/settings/search", "/api/settings/profile"


def test_the_first_save_fills_in_the_defaults(test_app):
    assert test_app.get(SEARCH).status_code == 404
    saved = test_app.put(SEARCH, json={"keywords": {"include": ["python"]}}).json()
    expected = {
        "keywords": {"include": ["python"]}, "remote_only": False, "daily_limit": 10,
        "min_match_score": 30.0, "cv_modification_sensitivity": "balanced",
        "cv_tailoring_enabled": True, "max_results_per_source": 20, "salary_min": None,
        "countries": None,
    }
    assert {name: saved[name] for name in expected} == expected
    empty = test_app.get(PROFILE).json()
    assert (empty["id"], empty["full_name"]) == (0, "")
    saved = test_app.put(PROFILE, json={}).json()
    assert (saved["id"], saved["full_name"], saved["email"], saved["phone"]) == (1, "", "", None)


@pytest.mark.parametrize("url, first, change", [
    (SEARCH, {"keywords": {"include": ["go"]}, "remote_only": True, "max_job_age_days": 30},
     {"max_job_age_days": None}),
    (SEARCH, {"daily_limit": 42, "salary_min": 60000}, {"daily_limit": 7}),
    (PROFILE, {"full_name": "Alice", "phone": "+1-800-555-0100"}, {"location": "Berlin"}),
])
def test_a_later_save_changes_only_what_it_names(test_app, url, first, change):
    assert test_app.put(url, json=first).status_code == 200
    assert test_app.put(url, json=change).status_code == 200
    saved = test_app.get(url).json()
    assert {name: saved[name] for name in first | change} == first | change
