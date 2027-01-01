"""_parse_posted_date: naive UTC out, explicit unit words only."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from backend.scraping import json_utils
from backend.scraping.json_utils import _parse_posted_date

NOW = datetime(2026, 11, 14, 12, 0, 0)


@pytest.fixture
def frozen_now(monkeypatch) -> datetime:
    monkeypatch.setattr(json_utils, "naive_utc_now", lambda: NOW)
    return NOW


@pytest.mark.parametrize(
    "text,expected_delta",
    [
        ("3 minutes ago", timedelta(minutes=3)),
        ("il y a 12 minutes", timedelta(minutes=12)),
        ("5 min", timedelta(minutes=5)),
        ("2 hours ago", timedelta(hours=2)),
        ("il y a 1 heure", timedelta(hours=1)),
        ("3h", timedelta(hours=3)),
        ("il y a 3 jours", timedelta(days=3)),
        ("2 days ago", timedelta(days=2)),
        ("30+ days ago", timedelta(days=30)),
        ("1 week ago", timedelta(weeks=1)),
        ("il y a 2 semaines", timedelta(weeks=2)),
        ("il y a 2 mois", timedelta(days=60)),
        ("yesterday", timedelta(days=1)),
        ("Just posted", timedelta(0)),
    ],
)
def test_relative_dates(text, expected_delta, frozen_now):
    assert _parse_posted_date(text) == frozen_now - expected_delta


def test_relative_dates_are_naive(frozen_now):
    assert _parse_posted_date("2 hours ago").tzinfo is None


def test_iso_with_z_and_offset_become_naive_utc():
    assert _parse_posted_date("2026-11-13T10:00:00+02:00") == datetime(2026, 11, 13, 8, 0)
    assert _parse_posted_date("2026-11-13T08:00:00Z") == datetime(2026, 11, 13, 8, 0)
    assert _parse_posted_date("2026-11-13T08:00:00.123Z") == datetime(
        2026, 11, 13, 8, 0, 0, 123000
    )


def test_plain_dates_still_parse_and_are_naive():
    assert _parse_posted_date("2026-11-13") == datetime(2026, 11, 13)
    assert _parse_posted_date("2026-11-13T08:00:00") == datetime(2026, 11, 13, 8, 0)
    assert _parse_posted_date("13/11/2026") == datetime(2026, 11, 13)
    assert _parse_posted_date("November 13, 2026") == datetime(2026, 11, 13)


def test_12_dec_is_not_twelve_days_ago(frozen_now):
    assert _parse_posted_date("12 Dec") != frozen_now - timedelta(days=12)
    assert _parse_posted_date("12 Dec") is None


def test_bare_letters_are_not_units(frozen_now):
    assert _parse_posted_date("3 developers wanted") is None
    assert _parse_posted_date("4 weeks of holiday") == frozen_now - timedelta(weeks=4)
    assert _parse_posted_date("2 widgets") is None


@pytest.mark.parametrize("value", ["soon", "", None, "null", "none"])
def test_garbage_is_none(value):
    assert _parse_posted_date(value) is None


def test_age_limit_accepts_naive_posted_at():
    """The cutoff compares against the naive datetimes the parser returns."""
    from backend.models.schemas import RawJob
    from backend.scraping.custom_sites import recent
    from backend.utils.time import naive_utc_now

    dates = {
        "new": _parse_posted_date("2 days ago"), "old": _parse_posted_date("3 weeks ago"),
        "undated": None, "aware": naive_utc_now().replace(tzinfo=timezone.utc),
    }
    jobs = [RawJob(title=title, company="ACME", url="https://x.test", posted_at=posted)
            for title, posted in dates.items()]
    assert [job.title for job in recent(jobs, 7)] == ["new", "undated", "aware"]


@pytest.mark.parametrize(
    "value",
    [
        "0001-01-01T00:00:00+05:00",  # before year 1 once in UTC
        "9999-12-31T23:59:59-05:00",  # after year 9999 once in UTC
        "99999999999 days ago",  # more than a timedelta holds
        "999999 days ago",  # lands before year 1
    ],
)
def test_out_of_range_dates_return_none(value):
    assert _parse_posted_date(value) is None
