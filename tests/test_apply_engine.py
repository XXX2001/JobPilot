"""One attempt from the request to its recorded outcome; the form driver is a stand-in."""

from __future__ import annotations

import asyncio
import hashlib
import uuid
from datetime import date, timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy import select

from backend.applier import prepare
from backend.applier.engine import ApplicationEngine, ApplyMode
from backend.applier.harness import runner
from backend.applier.manual_apply import ApplicationResult, open_for_owner
from backend.applier.review import Attempt, ReviewTimedOut
from backend.config import settings
from backend.database import AsyncSessionLocal
from backend.models import Application, ApplicationEvent, Job, JobMatch, PrepareRequest
from backend.utils.time import naive_utc_now

URL = "https://jobs.example.com/apply"


async def seed_job(matches: int = 1) -> list[int]:
    """One job that *matches* match ids lead to."""
    tag = uuid.uuid4().hex[:8]
    async with AsyncSessionLocal() as db:
        job = Job(title="Engineer", company=f"S{tag}", location="", url=f"https://s/{tag}",
                  dedup_hash=hashlib.md5(tag.encode()).hexdigest())
        db.add(job)
        await db.flush()
        rows = [JobMatch(job_id=job.id, score=90.0, status="new", batch_date=date(2026, 1, 1 + i))
                for i in range(matches)]
        db.add_all(rows)
        await db.commit()
        return [m.id for m in rows]


async def rows_of(match_id: int) -> tuple[list[Application], list[str]]:
    """The applications of a match and the types of their events."""
    async with AsyncSessionLocal() as db:
        apps = list((await db.scalars(
            select(Application).where(Application.job_match_id == match_id))))
        events = list((await db.scalars(select(ApplicationEvent.event_type).where(
            ApplicationEvent.application_id.in_([a.id for a in apps])))))
        return apps, events


async def apply(engine: ApplicationEngine, match_id: int, mode=ApplyMode.AUTO, url=URL):
    async with AsyncSessionLocal() as db:
        return await engine.apply(match_id, mode, db, url)


@pytest.fixture
def driver(monkeypatch):
    """Stands in for the form driver; a test sets what it returns or raises."""
    fake = AsyncMock(return_value=ApplicationResult(status="confirmed", method="auto"))
    monkeypatch.setattr(runner, "harness_apply", fake)
    return fake


# ── What each outcome does to the row and to the place of the day ────────────


@pytest.mark.parametrize("said, row, keeps_place", [
    ("confirmed", "applied", True),
    ("needs_verification", "needs_verification", True),
    ("awaiting_user_submission", "awaiting_submission", False),
    ("cancelled", "cancelled", False),
    ("failed", "cancelled", False),
])
async def test_each_outcome_is_recorded(driver, said, row, keeps_place):
    driver.return_value = ApplicationResult(status=said, method="auto", message="m")
    (match_id,) = await seed_job()
    result = await apply(ApplicationEngine(10), match_id)
    assert result.status == said, result.message
    (app,), _ = await rows_of(match_id)
    assert app.status == row and (app.quota_reserved_at is not None) == keeps_place


async def test_a_driver_that_raises_leaves_the_send_in_doubt(driver):
    """Nobody knows what it did before; "failed" would invite a second send."""
    driver.side_effect = RuntimeError("secret value")
    (match_id,) = await seed_job()
    result = await apply(ApplicationEngine(10), match_id)
    assert result.status == "needs_verification" and "secret" not in result.message
    (app,), _ = await rows_of(match_id)
    assert app.quota_reserved_at is not None


async def test_a_cancelled_task_keeps_the_place_for_the_startup_sweep(driver):
    driver.side_effect = asyncio.CancelledError
    (match_id,) = await seed_job()
    with pytest.raises(asyncio.CancelledError):
        await apply(ApplicationEngine(10), match_id)
    (app,), _ = await rows_of(match_id)
    assert app.status == "pending" and app.quota_reserved_at is not None


@pytest.mark.parametrize("said, status, words, keeps_place", [
    ("confirmed", "needs_verification", "may have been submitted", True),
    ("awaiting_user_submission", "failed", "sent nothing", False),
])
async def test_a_result_that_cannot_be_recorded(driver, said, status, words, keeps_place):
    driver.return_value = ApplicationResult(status=said, method="auto")
    engine = ApplicationEngine(10)
    engine._recorder.record = AsyncMock(side_effect=RuntimeError("disk full"))
    (match_id,) = await seed_job()
    result = await apply(engine, match_id)
    assert result.status == status and words in result.message
    (app,), events = await rows_of(match_id)
    assert (app.quota_reserved_at is not None) == keeps_place
    assert "db_write_failed" in events


async def test_a_form_that_cannot_start_gives_its_place_back(driver, monkeypatch):
    monkeypatch.setattr(prepare, "begin", AsyncMock(side_effect=RuntimeError("no row")))
    (match_id,) = await seed_job()
    with pytest.raises(RuntimeError, match="no row"):
        await apply(ApplicationEngine(10), match_id)
    (app,), _ = await rows_of(match_id)
    assert app.quota_reserved_at is None
    driver.assert_not_awaited()


# ── What starts no form ──────────────────────────────────────────────────────


async def test_the_limit_of_the_day_refuses_before_the_form_opens(driver):
    (match_id,) = await seed_job()
    result = await apply(ApplicationEngine(daily_limit=0), match_id)
    assert result.status == "cancelled" and "limit" in result.message.lower()
    assert (await rows_of(match_id))[0] == []
    driver.assert_not_awaited()


async def test_a_second_form_is_refused_while_one_is_being_filled(driver):
    (match_id,) = await seed_job()
    engine = ApplicationEngine(10)
    async with engine._form_lock:
        result = await apply(engine, match_id)
    assert "another form" in result.message and (await rows_of(match_id))[0] == []


async def test_same_job_through_two_match_ids_is_applied_once(driver):
    first, second = await seed_job(matches=2)
    engine = ApplicationEngine(10)
    started, release = asyncio.Event(), asyncio.Event()

    async def slow(**_):
        started.set()
        await release.wait()
        return ApplicationResult(status="needs_verification", method="auto")

    driver.side_effect = slow
    running = asyncio.create_task(apply(engine, first))
    await asyncio.wait_for(started.wait(), 5)
    assert engine.busy
    duplicate = await asyncio.wait_for(apply(engine, second), 5)
    release.set()
    await running
    assert driver.await_count == 1
    assert duplicate.status == "cancelled" and "in progress" in duplicate.message
    assert (await rows_of(second))[0] == []  # refused before it took a place
    assert not engine.busy  # the job can be applied to again later


@pytest.mark.parametrize("url", ["", "javascript:alert(1)", "https://www.linkedin.com/jobs/1"])
async def test_an_address_that_jobpilot_may_not_open(driver, monkeypatch, url):
    monkeypatch.setitem(settings.__dict__, "SIGNED_IN_SITES", ())
    (match_id,) = await seed_job()
    result = await apply(ApplicationEngine(10), match_id, ApplyMode.ASSISTED, url)
    assert result.status in {"cancelled", "failed"}
    assert "Paste the employer's application link" in result.message
    driver.assert_not_awaited()


async def test_without_a_form_model_the_owner_gets_the_link(driver):
    driver.return_value = None
    (match_id,) = await seed_job()
    result = await apply(ApplicationEngine(10), match_id, ApplyMode.ASSISTED)
    assert result.status == "failed" and result.next_action_url == URL
    assert "form model" in result.message


async def test_forms_are_spaced_from_the_database():
    """A new engine, as after a restart, still knows when the last form ended."""
    (match_id,) = await seed_job()
    await ApplicationEngine()._pace(URL)  # the first one starts at once
    async with AsyncSessionLocal() as db:
        ended = naive_utc_now() - timedelta(seconds=100)
        db.add(PrepareRequest(
            job_match_id=match_id, apply_url=URL, host="jobs.example.com", status="closed",
            started_at=ended, finished_at=ended))
        await db.commit()
    engine = ApplicationEngine()
    await engine._pace("https://other.example.org/b")  # another site: 90 s are over
    with pytest.raises(prepare.Refused, match="next form on this site can start at"):
        await engine._pace(URL)


# ── The manual way ───────────────────────────────────────────────────────────


@pytest.mark.parametrize("opens, words", [
    ({"return_value": True}, "Opened"),
    ({"return_value": False}, "Could not open a browser"),  # as in a container
    ({"side_effect": OSError("no browser")}, "Could not open a browser"),
])
async def test_manual_opens_the_link_and_waits_for_the_owner(
    monkeypatch, tmp_path, driver, opens, words
):
    monkeypatch.setattr("backend.applier.manual_apply.Path.home", lambda: tmp_path)
    monkeypatch.setattr("backend.applier.manual_apply.webbrowser.open", MagicMock(**opens))
    (match_id,) = await seed_job()
    result = await apply(ApplicationEngine(10), match_id, ApplyMode.MANUAL)
    assert result.status == "awaiting_user_submission" and result.next_action_url == URL
    assert words in result.message
    (app,), _ = await rows_of(match_id)
    assert app.status == "awaiting_submission" and app.quota_reserved_at is None
    driver.assert_not_awaited()


def test_manual_copies_both_documents_when_they_share_a_name(monkeypatch, tmp_path):
    monkeypatch.setattr("backend.applier.manual_apply.Path.home", lambda: tmp_path)
    monkeypatch.setattr("backend.applier.manual_apply.webbrowser.open", lambda url: True)
    for folder in ("cv", "letter"):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / "doc.pdf").write_text(folder)
    result = open_for_owner(URL, tmp_path / "cv/doc.pdf", tmp_path / "letter/doc.pdf")
    assert "CV: doc.pdf" in result.message and "doc_cover_letter.pdf" in result.message
    assert (tmp_path / "Downloads/doc.pdf").read_text() == "cv"


# ── After a restart ──────────────────────────────────────────────────────────


async def _seed_stale() -> tuple[int, int, int]:
    (match_id,) = await seed_job()
    async with AsyncSessionLocal() as db:
        rows = [
            Application(job_match_id=match_id, method="auto", status="pending",
                        quota_reserved_at=naive_utc_now()),
            Application(method="manual", status="pending"),  # tracker entry, no reservation
        ]
        db.add_all(rows)
        await db.commit()
        return match_id, rows[0].id, rows[1].id


async def _status(app_id: int) -> str:
    async with AsyncSessionLocal() as db:
        return (await db.get(Application, app_id)).status


async def test_sweep_moves_stale_reservations_to_needs_verification():
    from backend.applier.recorder import sweep_stale_pending

    match_id, stale, tracker = await _seed_stale()
    async with AsyncSessionLocal() as db:
        assert await sweep_stale_pending(db) == 1
        assert await sweep_stale_pending(db) == 0  # idempotent
    (app,), events = await rows_of(match_id)
    assert app.id == stale and app.status == "needs_verification" and app.applied_at is None
    assert app.quota_reserved_at is not None and events == ["needs_verification"]
    async with AsyncSessionLocal() as db:
        assert (await db.get(JobMatch, match_id)).status == "applying"
    assert await _status(tracker) == "pending"


def test_startup_runs_the_sweep_and_the_job_cannot_be_replayed(request):
    match_id, stale, _ = asyncio.run(_seed_stale())
    client = request.getfixturevalue("test_app")  # runs the app lifespan
    assert asyncio.run(_status(stale)) == "needs_verification"
    resp = client.post(f"/api/applications/{match_id}/apply", json={"method": "manual"})
    assert resp.status_code == 409, resp.text


# ── The review of a filled form ──────────────────────────────────────────────


async def test_an_approval_during_the_broadcast_is_kept(monkeypatch):
    """The owner approves before the message that shows the form has returned (review M1)."""
    from backend.api.ws import manager

    attempt = Attempt(1)
    monkeypatch.setattr(
        manager, "broadcast", AsyncMock(side_effect=lambda _: attempt.approve({"#n": "B"})))
    await attempt.publish(MagicMock(screenshot=AsyncMock(return_value=b"png")), {"#n": "A"}, "")
    assert await asyncio.wait_for(attempt.approved(), 1) and attempt.corrections == {"#n": "B"}


async def test_an_old_approval_does_not_answer_a_new_review(monkeypatch):
    from backend.api.ws import manager

    monkeypatch.setattr(manager, "broadcast", AsyncMock())
    monkeypatch.setattr("backend.applier.review.REVIEW_WAIT_S", 0.01)
    attempt = Attempt(1)
    attempt.approve({"#n": "B"})
    await attempt.publish(MagicMock(screenshot=AsyncMock(return_value=b"png")), {"#n": "A"}, "")
    assert attempt.corrections == {}
    with pytest.raises(ReviewTimedOut):
        await attempt.approved()


async def test_the_owner_can_cancel_the_attempt_that_runs(driver):
    """The Cancel button of the screen arrives as a signal for the job."""
    engine = ApplicationEngine(10)
    (match_id,) = await seed_job()

    async def runs(*, attempt, **_kwargs):
        engine.signal_cancel(match_id + 1)
        other = attempt.cancel.is_set()
        engine.signal_cancel(match_id)
        assert not other and attempt.cancel.is_set()
        return ApplicationResult(status="cancelled", method="auto")

    driver.side_effect = runs
    assert (await apply(engine, match_id)).status == "cancelled"
    (app,), _ = await rows_of(match_id)
    assert app.status == "cancelled" and app.quota_reserved_at is None
