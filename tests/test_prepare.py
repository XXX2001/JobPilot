"""The prepare queue: one form at a time, paced from the database, sent only by the owner."""

import asyncio
import contextlib
import json
from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy import func, select, update

from backend.applier import LEGACY_APPLIED_ALIASES, POSSIBLY_SUBMITTED_STATUSES, prepare
from backend.applier.engine import ApplicantInfo, ApplicationEngine, ApplyMode
from backend.applier.manual_apply import ApplicationResult
from backend.applier.review import Attempt
from backend.browser import chrome
from backend.config import settings
from backend.database import AsyncSessionLocal
from backend.models import (
    Application,
    ApplicationEvent,
    AutopilotSetting,
    Job,
    JobMatch,
    OpenQuestion,
    PrepareRequest,
    SearchSettings,
)
from backend.utils.time import naive_utc_now
from tests.factories import make_job, make_job_match


async def seed(*urls, company="Invented Robotics", **job):
    """One job with one match per link; the match ids."""
    ids = []
    async with AsyncSessionLocal() as db:
        for url in urls:
            row = make_job(url=url, company=company, **job)
            db.add(row)
            await db.flush()
            match = make_job_match(job_id=row.id)
            db.add(match)
            await db.flush()
            ids.append(match.id)
        await db.commit()
    return ids


def link(number, host=None):
    return f"https://{host or f'site{number}.example'}/jobs/{number}"


async def enqueue(ids, links=None):
    async with AsyncSessionLocal() as db:
        return [row.id for row in await prepare.enqueue(db, ids, links or {})]


async def rows(model=PrepareRequest):
    async with AsyncSessionLocal() as db:
        return list(await db.scalars(select(model).order_by(model.id)))


async def next_at(now=None):
    async with AsyncSessionLocal() as db:
        return await prepare.plan_next(db, now or naive_utc_now())


async def ended(host, *, seconds_ago=0, status="closed", application="cancelled", blocked=False):
    """A form of the past on *host*."""
    (match_id,) = await seed(f"https://{host}/past/{len(await rows())}")
    at = naive_utc_now() - timedelta(seconds=seconds_ago)
    async with AsyncSessionLocal() as db:
        app = Application(job_match_id=match_id, method="assisted", status=application)
        db.add(app)
        await db.flush()
        if blocked:
            db.add(ApplicationEvent(
                application_id=app.id, event_type="site_blocked", event_date=at,
                details=prepare.blocked_text(host)))
        request = PrepareRequest(
            job_match_id=match_id, application_id=app.id, apply_url=f"https://{host}/past",
            host=host, status=status, started_at=at, finished_at=at,
        )
        db.add(request)
        await db.commit()
        return request.id


@pytest.fixture
def queue(monkeypatch):
    """The real engine and database; the form driver and Chrome are stand-ins."""
    engine = ApplicationEngine(daily_limit=10)
    state = SimpleNamespace(engine=engine, filled=[], message="Review the open tab.", during=None)

    async def fill(*, apply_url, request_id, **_):
        state.filled.append(apply_url)
        if state.during:
            await state.during(request_id)
        return ApplicationResult(
            status="awaiting_user_submission", method="assisted", message=state.message)

    monkeypatch.setattr("backend.applier.harness.runner.harness_apply", fill)
    monkeypatch.setattr(chrome, "ensure_chrome_running", MagicMock())
    monkeypatch.setattr(prepare, "find_tab", AsyncMock(return_value=None))
    monkeypatch.setattr(
        "backend.applier.harness.form_config.form_driver_enabled", AsyncMock(return_value=True))
    monkeypatch.setattr("backend.api.applications.application_inputs",
                        AsyncMock(return_value=(ApplicantInfo(), None, None)))
    monkeypatch.setattr(prepare, "_stopped", None)
    monkeypatch.setattr(prepare, "_alert_after", 0.0)
    monkeypatch.setattr(prepare, "_chrome_try_after", 0.0)
    app = SimpleNamespace(state=SimpleNamespace(apply_engine=engine))
    state.tick = lambda: prepare._tick(app)
    return state


async def age_forms(seconds=3600):
    """Let the pace pass."""
    async with AsyncSessionLocal() as db:
        for row in await db.scalars(select(PrepareRequest)):
            for name in ("started_at", "finished_at"):
                if getattr(row, name):
                    setattr(row, name, getattr(row, name) - timedelta(seconds=seconds))
        await db.commit()


# ── One request, one form ─────────────────────────────────────────────────────


async def test_nothing_starts_without_a_request(queue):
    await seed(link(1), triage="apply")
    await queue.tick()
    assert queue.filled == [] and await rows() == []


async def test_two_clicks_on_prepare_make_one_request(queue):
    (match_id,) = await seed(link(1))
    first, second = await asyncio.gather(enqueue([match_id, match_id]), enqueue([match_id]))
    assert first == second and len(await rows()) == 1


async def test_one_job_through_two_matches_is_one_request_and_a_twin_is_named(queue):
    (first, twin) = await seed(link(1), link(1) + "/apply?utm_source=board")
    async with AsyncSessionLocal() as db:
        again = make_job_match(
            job_id=(await db.get(JobMatch, first)).job_id, batch_date=date(2026, 1, 1))
        db.add(again)
        await db.commit()
    assert len(set(await enqueue([first, again.id]))) == 1
    with pytest.raises(prepare.Refused, match="same application link") as refused:
        await enqueue([twin])
    assert refused.value.match_ids == [twin]


async def test_form_is_filled_and_waits_for_the_owner(queue):
    (match_id,) = await seed(link(1))
    await enqueue([match_id])
    await queue.tick()
    (row,), (app,) = await rows(), await rows(Application)
    assert queue.filled == [link(1)]
    assert row.status == "needs_owner" and row.application_id == app.id
    assert app.status == "awaiting_submission" and app.applied_at is None
    await age_forms()
    await queue.tick()
    assert len(queue.filled) == 1


async def test_only_one_form_at_a_time(queue):
    ids = await seed(link(1), link(2), link(3))
    await enqueue(ids[:2])
    open_forms = most = 0

    async def during(_):
        nonlocal open_forms, most
        open_forms += 1
        most = max(most, open_forms)
        # Another tick and a click on "Apply" while the first form is being filled.
        await queue.tick()
        async with AsyncSessionLocal() as db:
            result = await queue.engine.apply(ids[2], ApplyMode.ASSISTED, db, link(3))
        assert result.status == "cancelled" and "another form" in result.message
        assert (await next_at())[1].reason == "filling"
        open_forms -= 1

    queue.during = during
    await queue.tick()
    assert most == 1 and queue.filled == [link(1)]


async def test_fourth_tab_waits(queue):
    ids = await seed(*(link(n) for n in range(1, 6)))
    await enqueue(ids[:4])
    for _ in range(5):
        await queue.tick()
        await age_forms()
    assert len(queue.filled) == 3
    row, pause = await next_at()
    assert row is None and pause.reason == "tabs"
    # "Apply" does not open a fourth one either.
    async with AsyncSessionLocal() as db:
        result = await queue.engine.apply(ids[4], ApplyMode.ASSISTED, db, link(5))
    assert result.status == "cancelled" and "waiting for you" in result.message
    assert len(await rows(Application)) == 3
    async with AsyncSessionLocal() as db:  # The owner deals with one of them.
        await prepare.release_not_sent(db, await db.get(Application, 1) or (
            await db.scalars(select(Application))).first(), sure=True)
    await queue.tick()
    assert len(queue.filled) == 4


async def test_tab_of_an_interrupted_form_still_counts(queue):
    for number in range(3):
        await ended(f"old{number}.example", seconds_ago=9999, status="failed",
                    application="needs_verification")
    async with AsyncSessionLocal() as db:
        await db.execute(update(PrepareRequest).values(target_id="tab"))
        await db.commit()
    await enqueue(await seed(link(1)))
    assert (await next_at())[1].reason == "tabs"


async def test_daily_limit_counts_sent_and_possibly_sent(queue):
    async with AsyncSessionLocal() as db:
        db.add(SearchSettings(id=1, keywords={}, remote_only=False, daily_limit=2,
                              min_match_score=0, cv_modification_sensitivity="balanced"))
        await db.commit()
    await ended("a.example", seconds_ago=1, application="applied")
    await ended("b.example", seconds_ago=1, status="ready", application="needs_verification")
    await enqueue(await seed(link(1)))
    row, pause = await next_at(naive_utc_now() + timedelta(hours=1))
    assert row is None and pause.reason == "daily_limit" and pause.until > naive_utc_now()


async def test_used_today_ignores_a_form_waiting_for_the_owner(queue):
    await ended("a.example", seconds_ago=1, status="ready", application="awaiting_submission")
    await ended("b.example", seconds_ago=1, application="applied")
    await ended("c.example", seconds_ago=1, application="needs_verification")
    async with AsyncSessionLocal() as db:
        assert await prepare._used_today(db) == 2


async def test_attempts_cap_stops_autopilots_picks_but_not_the_owners(queue, monkeypatch):
    monkeypatch.setattr(settings, "ATTEMPTS_PER_DAY_MAX", 1)
    async with AsyncSessionLocal() as db:
        db.add(AutopilotSetting(id=1, enabled=True, auto_pick=True))
        await db.commit()
    monkeypatch.setattr(prepare.autopilot, "opens_at", lambda state, now: None)
    await ended("a.example", seconds_ago=1)
    await enqueue(await seed(link(1)))
    async with AsyncSessionLocal() as db:
        await db.execute(update(PrepareRequest).values(auto_picked=True))
        await db.commit()
    later = naive_utc_now() + timedelta(hours=1)
    row, pause = await next_at(later)
    assert row is None and pause.reason == "attempts" and pause.until > naive_utc_now()
    async with AsyncSessionLocal() as db:
        await db.execute(update(PrepareRequest).values(auto_picked=False))
        await db.commit()
    assert (await next_at(later))[0] is not None


async def test_autopilot_reopens_its_chrome_but_not_beside_one_open_by_hand(queue, monkeypatch):
    monkeypatch.setattr(settings, "JOBPILOT_CHROME_VIEW_URL", "")
    monkeypatch.setattr(chrome, "running_endpoint", lambda: None)
    monkeypatch.setattr(chrome, "my_chrome_pids", lambda *_: [1])
    await prepare._reopen_chrome()
    chrome.ensure_chrome_running.assert_not_called()
    monkeypatch.setattr(prepare, "_chrome_try_after", 0.0)
    monkeypatch.setattr(chrome, "my_chrome_pids", lambda *_: [])
    await prepare._reopen_chrome()
    await prepare._reopen_chrome()  # Not again within ten minutes.
    chrome.ensure_chrome_running.assert_called_once()


# ── Pace ──────────────────────────────────────────────────────────────────────


async def test_gap_survives_restart(queue):
    await ended("ats.example", seconds_ago=100)
    await enqueue(await seed(link(1, "ats.example")))
    first = (await next_at())[1]
    assert first.reason == "pace"
    assert 480 <= (first.until - naive_utc_now()).total_seconds() + 101 <= 722
    # Nothing is kept in memory, and another look does not draw another gap.
    assert (await next_at())[1].until == first.until
    assert (await next_at(first.until))[0] is not None


async def test_other_host_goes_first_after_90_seconds(queue):
    await ended("ats.example", seconds_ago=60)
    await enqueue(await seed(link(1, "ats.example"), link(2)))
    assert (await next_at())[0] is None
    row, _ = await next_at(naive_utc_now() + timedelta(seconds=31))
    assert row.host == "site2.example"


async def test_blocked_host_doubles_wait(queue):
    async def wait_minutes():
        async with AsyncSessionLocal() as db:
            start, blocked = await prepare.next_start(db, "ats.example")
        return round((start - naive_utc_now()).total_seconds() / 60), blocked

    await ended("ats.example", seconds_ago=40 * 3600, blocked=True)
    await ended("ats.example", seconds_ago=30 * 3600, application="applied")  # a form that went through
    await ended("ats.example", seconds_ago=0, blocked=True)
    assert await wait_minutes() == (15, True)
    await ended("ats.example", blocked=True)
    assert await wait_minutes() == (30, True)
    await ended("ats.example")  # nor is a form the owner stopped
    await ended("ats.example", status="failed")  # a failure is no proof that the site is open
    assert (await wait_minutes())[0] == 30
    for _ in range(8):
        await ended("ats.example", blocked=True)
    assert await wait_minutes() == (24 * 60, True)
    async with AsyncSessionLocal() as db:
        assert (await prepare.next_start(db, "other.example"))[1] is False


async def test_an_employers_captcha_pauses_the_employer_and_not_the_board_that_led_there(queue):
    """And a form that began on the employer's own site pauses that host too."""
    async def paused(host):
        async with AsyncSessionLocal() as db:
            return (await prepare.next_start(db, host))[1]

    board = await ended("linkedin.com", status="needs_owner", application="awaiting_submission")
    await prepare.note_blocked(board, "https://careers.example.com/form")
    assert await paused("careers.example.com") and not await paused("linkedin.com")
    await prepare.note_blocked(board, "https://www.linkedin.com/jobs/view/1")
    assert await paused("linkedin.com")
    employer = await ended("jobs.example.org", status="needs_owner")
    await prepare.note_blocked(employer, "https://forms.example.net/1")
    assert await paused("jobs.example.org") and await paused("forms.example.net")


async def test_a_pause_of_the_version_before_goes_on(queue):
    await ended("ats.example", blocked=True)
    async with AsyncSessionLocal() as db:
        await db.execute(update(ApplicationEvent).values(
            details="The site asked for a CAPTCHA or refused the page."))
        await db.commit()
        assert (await prepare.next_start(db, "ats.example"))[1] is True
        assert (await prepare.next_start(db, "other.example"))[1] is False


async def test_apply_on_a_blocked_site_is_refused_at_once(queue):
    await ended("ats.example", blocked=True)
    (match_id,) = await seed(link(1, "ats.example"))
    async with AsyncSessionLocal() as db:
        result = await queue.engine.apply(
            match_id, ApplyMode.ASSISTED, db, link(1, "ats.example"))
    assert result.status == "cancelled" and "CAPTCHA" in result.message
    assert queue.filled == [] and len(await rows(Application)) == 1


# ── Restart ───────────────────────────────────────────────────────────────────


async def test_restart_during_filling_never_restarts_the_form(queue):
    from backend.applier.recorder import sweep_stale_pending

    (match_id,) = await seed(link(1))
    await enqueue([match_id])

    async def crash(_):
        raise asyncio.CancelledError

    queue.during = crash
    with pytest.raises(asyncio.CancelledError):
        await queue.tick()
    assert (await rows())[0].status == "filling"
    async with AsyncSessionLocal() as db:
        await sweep_stale_pending(db)
        assert await prepare.mark_interrupted(db) == 1
        assert await prepare.mark_interrupted(db) == 0
    (row,), (app,) = await rows(), await rows(Application)
    assert (row.status, row.reason) == ("failed", "interrupted")
    assert app.status == "needs_verification"
    queue.during = None
    await age_forms()
    await queue.tick()
    assert len(queue.filled) == 1
    with pytest.raises(prepare.Refused, match="say in JobPilot whether it was sent"):
        await enqueue([match_id])


async def test_row_left_filling_by_a_failed_write_does_not_block_the_queue(queue, monkeypatch):
    await enqueue(await seed(link(1), link(2)))
    monkeypatch.setattr(prepare, "finish", AsyncMock())
    await queue.tick()
    assert (await rows())[0].status == "filling"
    await queue.tick()  # The end of the first form is unknown, so the pace counts from here.
    await age_forms()
    await queue.tick()
    assert len(queue.filled) == 2 and (await rows())[0].status == "failed"


async def test_queued_requests_survive_a_restart(queue):
    await enqueue(await seed(link(1)))
    async with AsyncSessionLocal() as db:
        assert await prepare.mark_interrupted(db) == 0
    await queue.tick()
    assert queue.filled == [link(1)]


async def test_mark_interrupted_requeues_a_claimed_row_that_never_started(queue):
    await enqueue(await seed(link(1), link(2)))
    async with AsyncSessionLocal() as db:
        first, second = list(await db.scalars(select(PrepareRequest).order_by(PrepareRequest.id)))
        first.status = "filling"  # claimed, started_at still None
        second.status, second.started_at = "filling", naive_utc_now()
        await db.commit()
        assert await prepare.mark_interrupted(db) == 1
    first, second = await rows()
    assert (first.status, first.reason) == ("queued", None)
    assert (second.status, second.reason) == ("failed", "interrupted")


async def test_send_owns_a_hand_pick_even_when_the_site_was_disabled_before_start(queue, monkeypatch):
    from backend.api.prepare import _output
    from backend.applier import autopilot

    await enqueue(await seed(link(1)))
    async with AsyncSessionLocal() as db:
        db.add(AutopilotSetting(id=1, enabled=True, auto_pick=False))
        await db.commit()
    monkeypatch.setattr(autopilot, "opens_at", lambda *_: None)
    monkeypatch.setattr(prepare, "may_automate", lambda _: False)
    await queue.tick()
    async with AsyncSessionLocal() as db:
        (request,) = await _output(db)
        assert request.unattended and not request.auto_picked and request.status == "failed"
        assert request.reason.startswith("Not sent: JobPilot does not open") and "Paste" not in request.reason
        assert not await autopilot._retryable(db)


async def test_a_site_switched_off_fails_once_and_the_next_job_starts(queue, monkeypatch):
    await enqueue(await seed(link(1), link(2)))
    monkeypatch.setattr(prepare, "may_automate", lambda url: "site1.example" not in url)
    await queue.tick()
    assert queue.filled == []
    first, second = await rows()
    assert first.status == "failed" and "does not open" in (first.reason or "")
    assert second.status == "queued"
    await queue.tick()
    assert queue.filled == [link(2)]


# ── A second attempt ──────────────────────────────────────────────────────────


@pytest.mark.parametrize("status", sorted(prepare.BLOCKS_NEW_ATTEMPT - LEGACY_APPLIED_ALIASES))
async def test_unresolved_or_sent_application_blocks_every_way_in(queue, status):
    (match_id, twin) = await seed(link(1), link(1) + "?utm_source=x")
    async with AsyncSessionLocal() as db:
        db.add(Application(job_match_id=match_id, method="assisted", status=status))
        await db.commit()
    for asked in (match_id, twin):
        with pytest.raises(prepare.Refused) as refused:
            await enqueue([asked])
        assert refused.value.match_ids == [asked]
        for mode in ApplyMode:
            async with AsyncSessionLocal() as db:
                result = await queue.engine.apply(asked, mode, db, link(1))
            assert result.status == "cancelled"
    assert queue.filled == [] and len(await rows(Application)) == 1


def test_daily_limit_vocabulary_is_unchanged():
    assert not POSSIBLY_SUBMITTED_STATUSES & {"pending", "awaiting_submission"}


async def test_old_tab_is_closed_before_a_new_attempt(queue, monkeypatch):
    (match_id,) = await seed(link(1))
    await enqueue([match_id])
    await queue.tick()
    async with AsyncSessionLocal() as db:
        (await db.scalar(select(PrepareRequest))).target_id = "OLD"
        # The tracker sets the state without a look at the tab.
        (await db.scalar(select(Application))).status = "cancelled"
        await db.commit()
    await age_forms()
    await enqueue([match_id])
    close = AsyncMock(return_value=False)
    monkeypatch.setattr(prepare, "close_tab", close)
    await queue.tick()
    assert len(queue.filled) == 1  # Two filled tabs could both be sent.
    assert (await rows())[1].status == "failed" and "Close it" in (await rows())[1].reason
    close.return_value = True
    await age_forms()
    await enqueue([match_id])
    await queue.tick()
    assert len(queue.filled) == 2
    close.assert_awaited_with("OLD")


async def test_failed_record_does_not_leave_a_ready_request(queue):
    (match_id,) = await seed(link(1))
    await enqueue([match_id])
    queue.engine._recorder.record = AsyncMock(side_effect=RuntimeError("disk full"))
    await queue.tick()
    assert (await rows())[0].status == "failed"


async def test_apply_takes_the_place_of_the_queued_request(queue):
    (match_id,) = await seed(link(1))
    await enqueue([match_id])
    async with AsyncSessionLocal() as db:
        await queue.engine.apply(match_id, ApplyMode.ASSISTED, db, link(1))
    (row,) = await rows()
    assert row.status == "needs_owner"


async def test_request_taken_off_the_list_does_not_start(queue, monkeypatch):
    await enqueue(await seed(link(1)))

    async def slow_documents(*_):
        async with AsyncSessionLocal() as db:
            row = await db.scalar(select(PrepareRequest))
            assert row.status == "filling"
            await prepare.close(db, row, queue.engine)
        return ApplicantInfo(), None, None

    monkeypatch.setattr("backend.api.applications.application_inputs", slow_documents)
    await queue.tick()
    assert queue.filled == [] and (await rows())[0].status == "closed"
    assert all(app.status == "cancelled" for app in await rows(Application))


async def test_queue_keeps_its_requests_without_chrome(queue, monkeypatch):
    await enqueue(await seed(link(1)))
    monkeypatch.setattr(chrome, "ensure_chrome_running", MagicMock(side_effect=RuntimeError("x")))
    await queue.tick()
    assert (await rows())[0].status == "queued"
    async with AsyncSessionLocal() as db:
        assert (await prepare.pause_now(db)).reason == "chrome"


async def test_queue_keeps_its_requests_while_the_local_model_is_off(queue, monkeypatch):
    from backend.applier.harness import form_config

    model = SimpleNamespace(served_models=AsyncMock(side_effect=OSError("http://address")),
                            _client=SimpleNamespace(close=AsyncMock()))
    monkeypatch.setattr(form_config, "load_form_config", AsyncMock(
        return_value=form_config.FormModelConfig("local", "https://m.invalid/v1", "m", False)))
    monkeypatch.setattr(form_config, "form_models", lambda _: [model])
    await enqueue(await seed(link(1), link(2)))
    await queue.tick()
    assert {row.status for row in await rows()} == {"queued"}
    chrome.ensure_chrome_running.assert_not_called()
    async with AsyncSessionLocal() as db:
        pause = await prepare.pause_now(db)
    assert pause.reason == "form_model" and "address" not in pause.message
    assert "does not answer" in pause.message and form_config.LOCAL_ONLY_HINT in pause.message
    model.served_models = AsyncMock(return_value=["another"])
    await queue.tick()
    async with AsyncSessionLocal() as db:
        pause = await prepare.pause_now(db)
    assert "does not offer" in pause.message and form_config.LOCAL_ONLY_HINT in pause.message
    model.served_models = AsyncMock(return_value=["m"])
    await queue.tick()
    assert len(queue.filled) == 1


@pytest.mark.parametrize("v4, v6, offline", [
    ("wlp3s0 00000000 FE01A8C0 0003", "", False),
    ("docker0 000011AC 00000000 0001", "0" * 32 + " 00 x 00 y 1 1 0 200 lo", True),
    ("", "0" * 32 + " 00 x 00 y 1 1 0 3 wlp3s0", False),
])
async def test_no_form_starts_before_the_network_is_back_after_a_sleep(
        queue, monkeypatch, tmp_path, v4, v6, offline):
    (tmp_path / "route").write_text("Iface Destination Gateway Flags\n" + v4)
    (tmp_path / "ipv6_route").write_text(v6)
    monkeypatch.setattr(prepare, "_ROUTES", tmp_path)
    await enqueue(await seed(link(1)))
    await queue.tick()
    assert len(queue.filled) == (not offline)
    if offline:
        assert "no internet connection" in prepare._stopped.message
        assert (await rows())[0].status == "queued"  # the job keeps its try


async def test_an_address_that_may_not_get_a_form_is_not_called_a_server_that_is_off(
        queue, monkeypatch):
    from backend.applier.harness import form_config

    monkeypatch.setattr(form_config, "load_form_config", AsyncMock(
        return_value=form_config.FormModelConfig("local", "http://m.invalid/v1", "m", False)))
    await enqueue(await seed(link(1)))
    await queue.tick()
    async with AsyncSessionLocal() as db:
        pause = await prepare.pause_now(db)
    assert form_config.PLAIN_HTTP in pause.message and "m.invalid" not in pause.message
    assert "Correct it" in pause.message and not queue.filled


async def test_queue_goes_on_in_auto_while_the_local_model_is_off(queue, monkeypatch):
    from backend.applier.harness import form_config

    monkeypatch.setattr(form_config, "load_form_config", AsyncMock(
        return_value=form_config.FormModelConfig("auto", "https://m.invalid/v1", "m", False)))
    models = MagicMock(side_effect=AssertionError("the queue does not ask the server"))
    monkeypatch.setattr(form_config, "form_models", models)
    await enqueue(await seed(link(1)))
    await queue.tick()
    assert len(queue.filled) == 1 and prepare._stopped is None


async def test_link_pasted_while_chrome_starts_is_used(queue, monkeypatch):
    (match_id,) = await seed(link(1))
    await enqueue([match_id])

    async def obstacle():
        await enqueue([match_id], {match_id: link(2)})

    monkeypatch.setattr(prepare, "_obstacle", obstacle)
    await queue.tick()
    assert queue.filled == [link(2)]


async def test_sent_in_the_tracker_during_filling_is_kept(queue):
    (match_id,) = await seed(link(1))
    await enqueue([match_id])

    async def owner_says_sent(_):
        async with AsyncSessionLocal() as db:
            (await db.scalar(select(Application))).status = "applied"
            await db.commit()

    queue.during = owner_says_sent
    await queue.tick()
    assert (await rows(Application))[0].status == "applied"
    with pytest.raises(prepare.Refused, match="already sent"):
        await enqueue([match_id])


async def test_apply_never_opens_linkedin(queue):
    url = "https://www.linkedin.com/jobs/view/1"
    (match_id,) = await seed(url)
    async with AsyncSessionLocal() as db:
        result = await queue.engine.apply(match_id, ApplyMode.ASSISTED, db, url)
    assert "does not open LinkedIn" in result.message and await rows() == []


async def test_job_title_and_tracking_cannot_hide_a_duplicate_posting(queue):
    link = "https://www.linkedin.com/jobs/view/45678/"
    other = "https://www.linkedin.com/jobs/view/technician-45678?trackingId=z"
    first, twin = await seed(link, other)
    async with AsyncSessionLocal() as db:
        db.add(Application(job_match_id=first, method="auto", status="needs_verification"))
        await db.commit()
        assert await prepare.blocking_application(db, twin, other)
        assert not await prepare.blocking_application(db, twin, other.replace("45678", "45679"))


def test_greenhouse_addresses_of_one_posting():
    assert len({prepare.posting_key(url) for url in (
        "https://boards.greenhouse.io/acme/jobs/123",
        "https://job-boards.greenhouse.io/acme/jobs/123?gh_src=x",
        "https://acme.example/careers?gh_jid=123")}) == 1
    assert prepare.posting_key("https://a.example/jobs/1") != prepare.posting_key(
        "https://a.example/jobs/2")


async def test_missing_cv_is_reported(queue, monkeypatch):
    from backend.latex.artifacts import ArtifactError

    await enqueue(await seed(link(1)))
    monkeypatch.setattr("backend.api.applications.application_inputs",
                        AsyncMock(side_effect=ArtifactError("No base CV is configured.")))
    await queue.tick()
    (row,) = await rows()
    assert (row.status, row.reason) == ("failed", "No base CV is configured.")
    assert await rows(Application) == []


async def test_questions_belong_to_the_present_attempt(queue):
    (match_id,) = await seed(link(1))
    async with AsyncSessionLocal() as db:
        db.add(OpenQuestion(job_match_id=match_id, question="Old?", kind="fact"))
        await db.commit()

    async def asks(request_id):
        async with AsyncSessionLocal() as db:
            assert (await db.get(PrepareRequest, request_id)).status == "filling"
            db.add(OpenQuestion(job_match_id=match_id, question="New?", kind="fact"))
            await db.commit()

    queue.during = asks
    await enqueue([match_id])
    await queue.tick()
    assert [(q.question, q.status) for q in await rows(OpenQuestion)] == [
        ("Old?", "dropped"), ("New?", "open")]


# ── Tabs ──────────────────────────────────────────────────────────────────────


class Tab:
    def __init__(self, text, form=False):
        self.text, self.form, self.closed = text, form, False

    async def evaluate(self, _script):
        return json.dumps({"url": "https://ats.example/x", "invalid": 0, "text": self.text,
                           "form": self.form})

    async def close(self):
        self.closed = True


@pytest.fixture
def tab(queue, monkeypatch):
    page = Tab("Your details. After your application has been received we call you.", form=True)
    monkeypatch.setattr(
        prepare, "find_tab", AsyncMock(side_effect=lambda _: None if page.closed else page))

    async def opened(request_id):
        async with AsyncSessionLocal() as db:
            (await db.get(PrepareRequest, request_id)).target_id = "TAB"
            await db.commit()

    queue.during = opened
    return page


async def filled(queue):
    (match_id,) = await seed(link(1))
    await enqueue([match_id])
    await queue.tick()
    return match_id, (await rows(Application))[0].id


async def check():
    async with AsyncSessionLocal() as db:
        return [item["outcome"] for item in await prepare.check_waiting(db)]


async def test_confirmation_in_the_tab_means_applied(queue, tab):
    match_id, _ = await filled(queue)
    assert await check() == ["open"]
    tab.form, tab.text = False, "Thank you for applying!"
    assert await check() == ["confirmed"]
    (app,), (row,) = await rows(Application), await rows()
    assert app.status == "applied" and app.confirmation_source == "destination"
    assert "Thank you" in app.confirmation_evidence and app.applied_at
    assert row.status == "closed" and await check() == []
    async with AsyncSessionLocal() as db:
        assert (await db.get(JobMatch, match_id)).status == "applied"


async def test_words_shown_before_the_owner_sent_prove_nothing(queue, tab):
    await filled(queue)
    tab.form = False  # The review step, with the same sentence as before.
    assert await check() == ["open"]
    tab.form, tab.text = True, "Thank you for applying!"  # A form is still there.
    assert await check() == ["open"]
    # A new DB session sees the persisted comparison even with no Python cache.
    (request,) = await rows()
    assert "Your details" not in str(request.receipt_baseline)
    assert "application has been received" in request.receipt_baseline["phrases"]
    tab.form = False
    assert await check() == ["confirmed"]
    assert (await rows(Application))[0].status == "applied"


async def test_closed_tab_is_not_not_sent(queue, tab):
    match_id, _ = await filled(queue)
    tab.closed = True
    assert await check() == ["closed"]
    assert (await rows(Application))[0].status == "awaiting_submission"
    assert (await rows())[0].status == "needs_owner"
    await enqueue([match_id])  # Prepare again gives the same request, not a second form.
    await age_forms()
    await queue.tick()
    assert len(await rows()) == len(queue.filled) == 1


async def test_chrome_without_an_answer_is_not_a_closed_tab(queue, tab, monkeypatch):
    _, app_id = await filled(queue)
    monkeypatch.setattr(prepare, "find_tab", AsyncMock(side_effect=prepare.Refused("silent")))
    assert await check() == ["unreadable"]
    async with AsyncSessionLocal() as db:
        with pytest.raises(prepare.Refused, match="could not close"):
            await prepare.release_not_sent(db, await db.get(Application, app_id))
    assert (await rows(Application))[0].status == "awaiting_submission"


async def test_not_sent_closes_the_tab_and_allows_a_new_attempt(queue, tab):
    match_id, app_id = await filled(queue)
    async with AsyncSessionLocal() as db:
        await prepare.release_not_sent(db, await db.get(Application, app_id))
    assert tab.closed and (await rows(Application))[0].status == "cancelled"
    async with AsyncSessionLocal() as db:
        assert (await db.get(JobMatch, match_id)).status == "new"
    await enqueue([match_id])
    await age_forms()
    await queue.tick()
    assert len(queue.filled) == 2


async def test_not_sent_asks_again_when_the_tab_shows_a_confirmation(queue, tab):
    _, app_id = await filled(queue)
    tab.form, tab.text = False, "Thank you for applying!"
    async with AsyncSessionLocal() as db:
        app = await db.get(Application, app_id)
        with pytest.raises(prepare.Refused) as refused:
            await prepare.release_not_sent(db, app)
        assert refused.value.can_confirm and not tab.closed
        assert (await rows(Application))[0].status == "awaiting_submission"
        await prepare.release_not_sent(db, app, sure=True)
    assert (await rows(Application))[0].status == "cancelled" and tab.closed


async def test_page_after_a_sign_in_is_no_confirmation(queue, tab):
    queue.message = "Sign-in needed on ats.example"
    await filled(queue)
    tab.form, tab.text = False, "My applications. Application received on 3 December"
    assert await check() == ["open"]
    assert (await rows(Application))[0].status == "awaiting_submission"


async def test_filled_tab_goes_when_the_tracker_gives_the_application_up(queue, tab, test_app):
    _, app_id = await filled(queue)
    reply = await asyncio.to_thread(
        test_app.patch, f"/api/applications/{app_id}", json={"status": "cancelled"})
    assert reply.status_code == 200 and tab.closed


async def test_old_tab_of_a_twin_posting_is_closed(queue, tab):
    _, app_id = await filled(queue)
    async with AsyncSessionLocal() as db:
        (await db.get(Application, app_id)).status = "cancelled"
        await db.commit()
    (twin,) = await seed(link(1) + "?utm_source=board")
    await age_forms()
    async with AsyncSessionLocal() as db:
        await prepare._settle(db)
        await db.commit()
    await enqueue([twin])
    queue.during = None
    await queue.tick()
    assert tab.closed and len(queue.filled) == 2


# ── Phone alert ───────────────────────────────────────────────────────────────


async def test_one_summary_a_day_without_names(queue, monkeypatch):
    import backend.monitor.notify as notify

    class Noon(prepare.datetime):
        @classmethod
        def now(cls, tz=None):
            return super().now(tz).replace(hour=12)

    monkeypatch.setattr(prepare, "datetime", Noon)
    monkeypatch.setattr(settings, "NTFY_URL", "https://ntfy.invalid/topic")
    send = AsyncMock(return_value=False)
    monkeypatch.setattr(notify, "notify_text", send)
    await ended("a.example", seconds_ago=10, status="ready", application="awaiting_submission")
    await queue.tick()
    send.assert_not_awaited()  # The owner is probably still there.
    await age_forms(1200)
    await queue.tick()
    send.return_value = True  # The first try was lost: it is sent again, but not at once.
    await queue.tick()
    assert send.await_count == 1
    monkeypatch.setattr(prepare, "_alert_after", 0.0)
    await queue.tick()
    await queue.tick()
    assert send.await_count == 2
    assert send.await_args.args == ("JobPilot", "1 form ready")
    assert "Invented" not in repr(send.await_args_list)


# ── Routes ────────────────────────────────────────────────────────────────────


@pytest.fixture
def client(queue, test_app):
    return test_app


def test_job_without_an_employer_link_answers_409(client):
    good, linkedin, indeed = asyncio.run(seed(
        link(1), "https://www.linkedin.com/jobs/view/1", "https://fr.indeed.com/viewjob?jk=1"))
    for match_id, name in ((linkedin, "LinkedIn"), (indeed, "Indeed")):
        reply = client.post("/api/prepare", json={"match_ids": [good, match_id]})
        assert reply.status_code == 409
        assert reply.json() == {
            "detail": f"JobPilot does not open {name}. Paste the employer's application link.",
            "match_ids": [match_id],
            "needs_link": True,
        }
    assert client.get("/api/prepare").json() == {"requests": [], "pause": None, "enabled": True}
    reply = client.post("/api/prepare", json={
        "match_ids": [linkedin], "links": {str(linkedin): link(7)}})
    assert reply.status_code == 200
    assert [(r["job_match_id"], r["apply_url"]) for r in reply.json()["requests"]] == [
        (linkedin, link(7))]
    # A twin through the same link can be solved with a link; an application already sent cannot.
    twin, sent = asyncio.run(seed(link(7), link(8)))

    async def add_sent():
        async with AsyncSessionLocal() as db:
            db.add(Application(job_match_id=sent, method="assisted", status="applied"))
            await db.commit()

    asyncio.run(add_sent())
    for match_id, needs_link in ((twin, True), (sent, False)):
        reply = client.post("/api/prepare", json={"match_ids": [match_id]})
        assert reply.status_code == 409 and reply.json()["match_ids"] == [match_id]
        assert reply.json()["needs_link"] is needs_link


def test_request_shape_and_private_fields(client):
    (match_id,) = asyncio.run(seed(link(1)))

    async def fill():
        async with AsyncSessionLocal() as db:
            app = Application(job_match_id=match_id, method="assisted",
                              status="awaiting_submission")
            db.add_all([app, OpenQuestion(job_match_id=match_id, question="Start date?",
                                          options=[], kind="fact")])
            await db.flush()
            db.add(PrepareRequest(
                job_match_id=match_id, application_id=app.id, apply_url=link(1),
                host="site1.example", status="needs_owner", target_id="SECRET-TAB",
                reason="Sign-in needed on site1.example",
                new_answers=[{"question": "Remote?", "value": "Yes", "fact_id": "answer_1",
                              "options": ["Yes", "No"], "new": True},
                             {"question": "Why us?", "value": "Robots.", "fact_id": None,
                              "options": [], "new": True},
                             {"question": "First name", "value": "Mira", "fact_id": "first_name",
                              "options": [], "new": False}]))
            await db.commit()

    asyncio.run(fill())
    body = client.get("/api/prepare").json()
    (item,) = body["requests"]
    assert set(item) == {
        "id", "job_match_id", "job_id", "title", "company", "apply_url", "host", "status", "waiting_for",
        "handover", "reason", "model", "steps", "seconds", "requested_at", "started_at", "finished_at",
        "application_id", "application_status", "auto_picked", "unattended", "accepted_terms", "questions",
        "answers", "cv_note"}
    assert not item["unattended"]
    assert item["waiting_for"] == "signin"
    assert item["handover"] is None  # no phone link is open; a link never shows its secret here
    assert item["application_status"] == "awaiting_submission"
    assert [q["question"] for q in item["questions"]] == ["Start date?"]
    assert item["answers"] == [
        {"question": "Remote?", "value": "Yes", "new": True, "written": False, "model": None},
        {"question": "Why us?", "value": "Robots.", "new": True, "written": True, "model": None},
        {"question": "First name", "value": "Mira", "new": False, "written": False,
         "model": None},
    ]
    checked = client.post("/api/prepare/check").json()
    assert set(checked) == {"requests", "pause", "enabled", "checked"}

    assert client.post(f"/api/prepare/{item['id']}/close").status_code == 200
    client.post("/api/prepare/check")
    assert asyncio.run(rows())[0].new_answers == []  # nothing private stays behind


def test_not_sent_route(client):
    (match_id,) = asyncio.run(seed(link(1)))

    async def add(status):
        async with AsyncSessionLocal() as db:
            app = Application(job_match_id=match_id, method="assisted", status=status)
            db.add(app)
            await db.commit()
            return app.id

    assert client.post("/api/applications/999999/not-sent").status_code == 404
    applied = asyncio.run(add("applied"))
    assert client.post(f"/api/applications/{applied}/not-sent").status_code == 409
    doubtful = asyncio.run(add("needs_verification"))
    reply = client.post(f"/api/applications/{doubtful}/not-sent")
    assert reply.status_code == 409 and reply.json()["can_confirm"] is True
    reply = client.post(f"/api/applications/{doubtful}/not-sent?sure=true")
    assert reply.status_code == 200 and reply.json()["status"] == "cancelled"
    pending = asyncio.run(add("pending"))  # as after a result that could not be recorded
    attempts = client.app.state.apply_engine._attempts
    attempts[match_id] = Attempt(match_id, reservation=pending)
    assert client.post(f"/api/applications/{pending}/not-sent?sure=true").status_code == 409
    attempts.clear()
    assert client.post(f"/api/applications/{pending}/confirm-submitted").json()[
        "status"] == "applied"


def test_close_and_errors(client, monkeypatch):
    (match_id,) = asyncio.run(seed(link(1)))
    (item,) = client.post("/api/prepare", json={"match_ids": [match_id]}).json()["requests"]
    reply = client.post(f"/api/prepare/{item['id']}/close")
    assert reply.status_code == 200 and reply.json()["status"] == "closed"
    assert client.get("/api/prepare").json()["requests"] == []
    assert client.post("/api/prepare/999999/close").status_code == 404
    assert client.post("/api/prepare", json={"match_ids": [999999]}).status_code == 404
    assert client.post("/api/prepare", json={"match_ids": []}).status_code == 422
    monkeypatch.setattr("backend.applier.harness.form_config.form_driver_enabled",
                        AsyncMock(return_value=False))
    reply = client.post("/api/prepare", json={"match_ids": [match_id]})
    assert reply.status_code == 409 and "form model" in reply.json()["detail"]


# ── A real Chrome ─────────────────────────────────────────────────────────────


async def test_real_tab_is_read_and_closed_alone(tmp_path, monkeypatch):
    import shutil
    import urllib.parse
    import urllib.request

    if shutil.which(chrome.CHROME) is None:
        pytest.skip("Chrome is not installed")
    monkeypatch.setattr(settings, "JOBPILOT_CHROME_VIEW_URL", "")
    profile = tmp_path / "jobpilot-chrome"
    monkeypatch.setattr(chrome, "chrome_dir", lambda: profile)
    assert await prepare.find_tab("ANY") is None  # Chrome is not running.
    endpoint = await asyncio.to_thread(
        chrome.ensure_chrome_running, profile, 0, ["--headless=new", "--password-store=basic"])
    try:
        def new(html):
            url = f"http://127.0.0.1:{endpoint['port']}/json/new?data:text/html," + (
                urllib.parse.quote(urllib.parse.quote(html)))
            request = urllib.request.Request(url, method="PUT")
            return json.load(urllib.request.urlopen(request, timeout=5))["id"]

        owners = await asyncio.to_thread(new, "<p>Owner</p>")
        mine = await asyncio.to_thread(new, "<p>Thank you for applying</p>")
        for _ in range(50):
            page = await prepare._probe(await prepare.find_tab(mine))
            if page["text"]:
                break
            await asyncio.sleep(0.1)
        assert "Thank you for applying" in page["text"] and page["form"] is False
        assert await prepare.close_tab(mine)
        assert await prepare.find_tab(mine) is None
        assert await prepare.find_tab(owners) is not None
        monkeypatch.setattr(chrome, "running_endpoint", lambda: None)  # It hangs.
        assert await prepare.close_tab(owners) is False
    finally:
        with contextlib.suppress(Exception):
            await asyncio.to_thread(chrome.close_chrome, endpoint["ws"])
        assert await asyncio.to_thread(chrome.wait_gone, profile)
    async with AsyncSessionLocal() as db:
        assert await db.scalar(select(func.count(Job.id))) == 0


async def test_an_objection_to_a_read_holds_the_forms_and_an_unreadable_page_does_not(queue):
    """One account, one stop. A page in a new layout is no objection: it holds the reader only."""
    from backend.browser import choices
    from backend.scraping import budget
    from backend.scraping.chrome_reader import ChromePostings

    choices.remember_sites(("linkedin",))
    linkedin = "https://www.linkedin.com/jobs/view/1"
    own, other = await seed(linkedin, link(2))
    await enqueue([own])
    reader = ChromePostings(SimpleNamespace(state=SimpleNamespace()))
    site = reader._sites["linkedin"]
    ticket = budget.Ticket(budget.signed_in_key("linkedin.com"), 0.0, "enrich")

    for _ in range(2):
        await reader._unreadable(site, ticket, "enrich", "")
    assert (await reader.hold(linkedin)).kind == "stopped"
    assert (await next_at())[0].apply_url == linkedin

    stopped = await reader._stop(site, ticket, "HTTP 999")
    budget._locks.clear()  # a new process knows only the database row
    row, pause = await next_at()
    assert row is None and pause.reason == "site_blocked"
    assert abs(pause.until - stopped.until) < timedelta(seconds=5)
    assert "LinkedIn" in pause.message and "HTTP 999" in pause.message
    async with AsyncSessionLocal() as db:
        pressed = await queue.engine.apply(own, ApplyMode.ASSISTED, db, linkedin)
    assert pressed.status == "cancelled" and "HTTP 999" in pressed.message
    await enqueue([other])
    assert (await next_at())[0].apply_url == link(2)
    assert [r.status for r in await rows()] == ["queued", "queued"] and queue.filled == []
    async with AsyncSessionLocal() as db:  # its job takes no place of the others
        assert await prepare._room(db) == min(
            await prepare.resolve_daily_limit(db), settings.ATTEMPTS_PER_DAY_MAX) - 1

    # A page that cannot be read does not end the stop for the forms.
    await budget.settle(ticket, refused=True, note=budget.UNREADABLE["enrich"])
    assert (await budget.objection("linkedin.com")).note == "HTTP 999"


async def test_the_days_number_of_reads_never_holds_a_form(monkeypatch):
    from backend.browser import choices
    from backend.scraping import budget

    monkeypatch.setattr(settings, "CHROME_READ_DAILY", 1)
    choices.remember_sites(("linkedin",))
    await enqueue(await seed("https://www.linkedin.com/jobs/view/1"))
    for _ in range(2):
        await budget.form_visit("linkedin.com")
    wait = await budget.waits(budget.signed_in_key("linkedin.com"))
    assert wait.kind == "daily"  # the reader waits after a form
    assert (await next_at())[0] is not None


async def test_jobs_of_a_signed_out_site_wait_and_other_sites_go_on():
    from backend.browser import choices

    choices.remember_sites(("linkedin",))
    linkedin = "https://www.linkedin.com/jobs/view/1"
    first, second = await seed(linkedin, link(2))
    await enqueue([first, second])
    choices.remember_paused({"linkedin"})

    row, pause = await next_at()
    assert pause is None and row.apply_url == link(2)

    async with AsyncSessionLocal() as db:
        other = await db.get(PrepareRequest, row.id)
        other.status = "closed"
        await db.commit()
    row, pause = await next_at()
    assert row is None and pause.reason == "signed_out"
    assert [r.status for r in await rows()][0] == "queued"

    choices.remember_paused(set())
    row, pause = await next_at()
    assert row is not None and row.apply_url == linkedin
