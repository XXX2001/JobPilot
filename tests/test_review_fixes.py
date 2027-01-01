"""Fixes from the whole-branch review (C1/C2, I1–I11, M1)."""

from __future__ import annotations

import asyncio
import json
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


# ── C2: no replay of a possibly-submitted or prepared job ────────────────────


async def _seed_match(status="new", app_status=None, method="auto"):
    import hashlib

    from backend.database import AsyncSessionLocal
    from backend.models.application import Application
    from backend.models.job import Job, JobMatch

    tag = uuid.uuid4().hex[:8]
    company, title = f"R{tag}", "Engineer"
    async with AsyncSessionLocal() as db:
        job = Job(
            title=title, company=company, location="", url=f"https://r/{tag}",
            dedup_hash=hashlib.md5(f"{company}|{title}|".lower().encode()).hexdigest(),
        )
        db.add(job)
        await db.flush()
        m = JobMatch(job_id=job.id, score=90.0, status=status)
        db.add(m)
        await db.flush()
        if app_status:
            db.add(Application(job_match_id=m.id, method=method, status=app_status))
        await db.commit()
        return m.id, company, title


@pytest.mark.parametrize("match_status", ["applying", "applied", "skipped"])
def test_batch_does_not_requeue_an_actioned_job(match_status):
    from backend.database import AsyncSessionLocal
    from backend.matching.filters import JobFilters
    from backend.matching.matcher import JobMatcher
    from backend.models.schemas import JobDetails
    from backend.scheduler.batch_runner import BatchRunner

    async def go():
        _mid, company, title = await _seed_match(status=match_status)
        runner = BatchRunner(scraper=None, matcher=JobMatcher(), cv_pipeline=None, db_factory=AsyncSessionLocal)
        async with AsyncSessionLocal() as db:
            return await runner._store_matches(db, [(JobDetails(title=title, company=company), 90.0)], JobFilters())

    assert asyncio.run(go()) == []


@pytest.mark.parametrize("app_status", ["needs_verification", "applied"])
def test_apply_refuses_replay_of_a_possible_or_confirmed_submission(test_app, app_status):
    from unittest.mock import MagicMock

    from backend.applier.engine import ApplicationEngine

    mid, *_ = asyncio.run(_seed_match(status="applying", app_status=app_status))
    engine = MagicMock(spec=ApplicationEngine)
    engine.apply = AsyncMock()
    test_app.app.state.apply_engine = engine

    resp = test_app.post(f"/api/applications/{mid}/apply", json={"method": "manual"})

    assert resp.status_code == 409, resp.text
    engine.apply.assert_not_awaited()


# ── I1: same-origin commands work on any port ────────────────────────────────


def test_same_origin_command_on_a_custom_port_is_allowed(test_app):
    h = {"Host": "localhost:9000", "Origin": "http://localhost:9000"}
    assert test_app.post("/api/applications", json={"method": "manual"}, headers=h).status_code == 201
    evil = {"Host": "localhost:9000", "Origin": "http://localhost:9001"}
    assert test_app.post("/api/applications", json={"method": "manual"}, headers=evil).status_code == 403


# ── I4: ambiguous pages are never "rejected" ─────────────────────────────────


def test_confirmation_wins_over_unrelated_invalid_forms():
    from backend.applier.verification import classify_page

    check = classify_page(text="Thanks for applying!", invalid_count=1, url="u", before_url="u")
    assert check.outcome == "confirmed"


@pytest.mark.parametrize(
    ("text", "invalid", "before"),
    [
        ("Fields marked * are required. Apply now", 0, "u"),  # boilerplate, no invalid field
        ("Apply now", 2, "https://other/after"),  # navigated: the old form's state is unknown
    ],
)
def test_ambiguous_pages_need_verification(text, invalid, before):
    from backend.applier.verification import classify_page

    assert classify_page(text=text, invalid_count=invalid, url="u", before_url=before).outcome == "unknown"


def test_invalid_fields_on_the_unchanged_page_reject():
    from backend.applier.verification import classify_page

    assert classify_page(text="Apply", invalid_count=1, url="u", before_url="u").outcome == "rejected"


# ── I7: Today uses the same quota and the real "to submit" statuses ──────────


def test_today_page_agrees_with_the_quota_guard_and_lists_unsubmitted_work(test_app):
    from backend.applier.daily_limit import DailyLimitGuard
    from backend.database import AsyncSessionLocal

    asyncio.run(_seed_match(status="applying", app_status="awaiting_submission", method="manual"))

    async def guard():
        async with AsyncSessionLocal() as db:
            g = await DailyLimitGuard.from_settings(db)
            return g.limit, await g.used_today()

    body = test_app.get("/api/today").json()
    limit, used = asyncio.run(guard())
    assert (body["week_stats"]["daily_limit_total"], body["week_stats"]["daily_limit_used"]) == (limit, used)
    kinds = {a["kind"]: a["count"] for a in body["blocked_actions"]["actions"]}
    assert kinds.get("pending_application", 0) >= 1
