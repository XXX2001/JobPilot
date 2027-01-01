"""Autopilot's switch, hours, picked jobs, pace and tabs."""

import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select, update

from backend.applier import autopilot, prepare
from backend.config import settings
from backend.database import AsyncSessionLocal
from backend.models import (
    Application,
    ApplicationEvent,
    AutopilotSetting,
    Job,
    JobMatch,
    PrepareRequest,
    SearchSettings,
)
from backend.monitor.shortlist import criteria_hash
from backend.utils.time import naive_utc_now
from tests.factories import make_job, make_job_match
from tests.test_prepare import ended, enqueue, link, next_at, queue, rows, seed  # noqa: F401


async def switch(**values):
    async with AsyncSessionLocal() as db:
        row = await db.get(AutopilotSetting, 1)
        if row is None:
            db.add(row := AutopilotSetting(id=1))
        for name, value in ({"enabled": True} | values).items():
            setattr(row, name, value)
        await db.commit()


async def state():
    async with AsyncSessionLocal() as db:
        return await autopilot.load(db)


@pytest.fixture
def always(monkeypatch):
    monkeypatch.setattr(autopilot, "opens_at", lambda state, now: None)


async def judged(number, score, *, triage="apply", host=None, digest=None, url=None, **match):
    """One job that the shortlist has read; its match id."""
    async with AsyncSessionLocal() as db:
        job = make_job(url=link(number, host) if url is None else url, company="Invented")
        db.add(job)
        await db.flush()
        row = make_job_match(job_id=job.id, score=score, triage=triage,
                             criteria_hash=digest or criteria_hash({}), **match)
        db.add(row)
        await db.commit()
        return row.id


# ── The one rule ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize("stored, paused, run, on", [
    (False, False, False, False), (True, False, False, True), (True, True, False, False),
    (False, False, True, True), (False, True, True, False), (True, True, True, False),
])
async def test_on_means_confirmed_or_this_run_and_not_paused(monkeypatch, stored, paused, run, on):
    monkeypatch.setattr(settings, "jobpilot_autopilot", run)
    await switch(enabled=stored, paused=paused)
    assert (await state()).on is on
    async with AsyncSessionLocal() as db:
        for env in (False, True):  # The review of the owner needs only one of the two.
            monkeypatch.setattr(settings, "jobpilot_auto_submit_enabled", env)
            assert await autopilot.may_press_send(db) is (on or env)


async def test_the_run_switch_gives_no_option(monkeypatch):
    monkeypatch.setattr(settings, "jobpilot_autopilot", True)
    found = await state()
    assert found.on and not (found.accept_terms or found.auto_pick or found.send_written)


# ── API ───────────────────────────────────────────────────────────────────────


def test_api_needs_a_confirmation_for_everything_that_allows_more(test_app: TestClient):
    first = test_app.get("/api/autopilot").json()
    assert first["on"] is False and first["source"] == "off" and first["confirmed_at"] is None
    assert "without showing them to you" in " ".join(first["confirmation"]["enabled"])
    assert set(first["confirmation"]) == {"enabled", "prepare", *autopilot.OPTIONS}
    assert test_app.put("/api/autopilot", json={"enabled": True}).status_code == 422
    assert test_app.get("/api/autopilot").json()["on"] is False
    done = test_app.put("/api/autopilot", json={"enabled": True, "confirm": True}).json()
    assert done["on"] is True and done["confirmed_at"] and not done["accept_terms"]
    for name in autopilot.OPTIONS:
        body = {"enabled": True, name: True}
        assert test_app.put("/api/autopilot", json=body).status_code == 422
        assert test_app.put("/api/autopilot", json=body | {"confirm": True}).json()[name] is True
        assert test_app.put("/api/autopilot", json={"enabled": True}).json()[name] is False
    assert test_app.get("/api/settings/status").json()["auto_submit_enabled"] is True
    assert test_app.post("/api/autopilot/pause", json={"paused": True}).json()["on"] is False
    assert test_app.get("/api/settings/status").json()["auto_submit_enabled"] is False
    # Saving the hours does not end a pause; switching on again does.
    assert test_app.put("/api/autopilot", json={"enabled": True}).json()["paused"] is True
    test_app.put("/api/autopilot", json={"enabled": False})
    again = test_app.put("/api/autopilot", json={"enabled": True, "confirm": True}).json()
    assert again["on"] is True


def test_api_switches_off_a_run_started_with_autopilot(test_app: TestClient, monkeypatch):
    monkeypatch.setattr(settings, "jobpilot_autopilot", True)
    assert test_app.get("/api/autopilot").json()["source"] == "run"
    off = test_app.put("/api/autopilot", json={"enabled": False}).json()
    assert off["on"] is False and off["paused"] is True


def test_saving_an_option_during_such_a_run_does_not_stop_it(test_app: TestClient, monkeypatch):
    monkeypatch.setattr(settings, "jobpilot_autopilot", True)
    body = {"enabled": False, "accept_terms": True, "confirm": True}
    saved = test_app.put("/api/autopilot", json=body).json()
    assert saved["on"] is True and saved["accept_terms"] is True


@pytest.mark.parametrize("hours", [
    ("20:00", "08:00"), ("08:00", "08:30"), ("8:00", "20:00"), ("08:00", "24:00"),
])
def test_api_refuses_odd_hours(test_app: TestClient, hours):
    body = {"enabled": False, "active_from": hours[0], "active_until": hours[1]}
    assert test_app.put("/api/autopilot", json=body).status_code == 422


def test_api_says_when_the_next_form_starts_outside_the_active_hours(
        test_app: TestClient, monkeypatch):
    from datetime import datetime

    from backend.applier import autopilot

    later = datetime(2026, 12, 29, 7, 38, 24)
    monkeypatch.setattr(autopilot, "opens_at", lambda state, now: later)
    assert test_app.get("/api/autopilot").json()["opens_at"] is None  # Off: nothing starts.
    on = test_app.put("/api/autopilot", json={"enabled": True, "confirm": True}).json()
    assert on["opens_at"] == "2026-12-29T07:38:24"
    monkeypatch.setattr(autopilot, "opens_at", lambda state, now: None)
    assert test_app.get("/api/autopilot").json()["opens_at"] is None


async def test_stage_prepare_needs_confirm_then_works_without_sending(test_app, monkeypatch):
    assert test_app.put(
        "/api/autopilot", json={"enabled": False, "stage": "prepare"}).status_code == 422
    done = test_app.put(
        "/api/autopilot", json={"enabled": False, "stage": "prepare", "confirm": True}).json()
    assert done["stage"] == "prepare" and done["on"] is False
    found = await state()
    assert found.stage == "prepare" and found.works and found.picks and not found.on


async def test_off_in_a_run_started_with_autopilot_stops_the_search_too(test_app, monkeypatch):
    monkeypatch.setattr(settings, "jobpilot_autopilot", True)
    refused = test_app.put(
        "/api/autopilot", json={"enabled": False, "stage": "prepare", "confirm": True})
    assert refused.status_code == 422 and (await state()).stage == "send"
    test_app.put("/api/autopilot", json={"enabled": False, "stage": "off"})
    found = await state()
    assert found.stage == "off" and found.stopped_since and not found.on


async def test_off_in_a_run_pauses_it_whatever_else_is_saved(test_app, monkeypatch):
    monkeypatch.setattr(settings, "jobpilot_autopilot", True)
    await switch(enabled=True)
    test_app.put("/api/autopilot", json={
        "enabled": False, "stage": "off", "active_from": "10:00", "active_until": "12:00"})
    assert not (await state()).on and (await state()).stage == "off"


async def test_the_daily_search_needs_a_saved_level_or_its_setting(test_app, monkeypatch):
    monkeypatch.setattr(settings, "SEARCH_REPEAT_HOURS", 0)
    await switch(enabled=True)
    assert (await state()).repeat_hours == 0  # As before the levels.
    test_app.put("/api/autopilot", json={"enabled": True, "stage": "find", "confirm": True})
    assert (await state()).repeat_hours == 24
    test_app.put("/api/autopilot", json={"enabled": False, "stage": "off"})
    assert (await state()).repeat_hours == 0


async def test_an_old_row_without_a_stage_follows_enabled_then_the_repeat_hours(monkeypatch):
    await switch(enabled=True)
    assert (await state()).stage == "send"
    await switch(enabled=False)
    monkeypatch.setattr(settings, "SEARCH_REPEAT_HOURS", 24)
    assert (await state()).stage == "find"
    monkeypatch.setattr(settings, "SEARCH_REPEAT_HOURS", 0)
    assert (await state()).stage == "off"


# ── Hours and pace ────────────────────────────────────────────────────────────


def local(day, hour, minute=0):
    return (datetime(2026, 3, day, hour, minute).astimezone()
            .astimezone(timezone.utc).replace(tzinfo=None))


def test_the_day_starts_a_little_later_every_day_and_the_same_after_a_restart():
    on = autopilot.Autopilot("settings")
    starts = [autopilot.opens_at(on, local(day, 1)) for day in range(2, 12)]
    assert starts == [autopilot.opens_at(on, local(day, 3)) for day in range(2, 12)]
    late = [start - local(day, 8, 30) for day, start in zip(range(2, 12), starts)]
    assert all(timedelta(0) <= wait <= timedelta(minutes=45) for wait in late)
    assert len(set(late)) == 10
    assert autopilot.opens_at(on, local(2, 12)) is None
    assert autopilot.opens_at(on, local(2, 20, 29)) is None
    # In the evening the next day is meant.
    assert autopilot.opens_at(on, local(2, 20, 30)) == starts[1]


async def test_no_form_starts_outside_the_hours(queue, monkeypatch):  # noqa: F811
    await enqueue(await seed(link(1)))
    await switch()
    until = naive_utc_now() + timedelta(hours=3)
    monkeypatch.setattr(autopilot, "opens_at", lambda state, now: until)
    await queue.tick()
    row, pause = await next_at()
    assert queue.filled == [] and (row, pause.reason, pause.until) == (None, "hours", until)
    await switch(paused=True)  # Without autopilot the owner's own queue has no hours.
    assert (await next_at())[0] is not None


async def test_prepare_outside_the_hours_lets_the_owner_start_but_waits_for_picks(monkeypatch):
    picked, own = await judged(1, 90), await judged(2, 50)
    async with AsyncSessionLocal() as db:
        await prepare.enqueue(db, [picked], {}, auto_picked=True)
    await switch(enabled=False, stage="prepare")
    until = naive_utc_now() + timedelta(hours=3)
    monkeypatch.setattr(autopilot, "opens_at", lambda state, now: until)
    row, pause = await next_at()
    assert row is None and pause.reason == "hours"
    await enqueue([own])
    row, pause = await next_at()
    assert pause is None and row is not None and row.job_match_id == own


async def test_the_gap_between_sites_is_a_little_longer_and_stays_the_same(always):
    last = await ended("one.example")
    await enqueue(await seed(link(1)))
    await switch()
    _, pause = await next_at()
    assert pause.until == (await next_at())[1].until
    (done, _) = await rows()
    gap = (pause.until - done.finished_at).total_seconds()
    assert gap == pytest.approx(autopilot.site_gap(last)) and 90 <= gap <= 135
    assert len({autopilot.site_gap(number) for number in range(20)}) == 20


async def test_a_captcha_still_pauses_the_site(always):
    await ended("one.example", seconds_ago=60, blocked=True, status="needs_owner",
                application="awaiting_submission")
    await enqueue(await seed(link(1, "one.example")))
    await switch()
    assert (await next_at())[1].reason == "site_blocked"


# ── Jobs it picks ─────────────────────────────────────────────────────────────


async def test_apply_first_is_queued_best_first_up_to_the_limit(queue, always):  # noqa: F811
    async with AsyncSessionLocal() as db:
        db.add(SearchSettings(id=1, keywords={}, daily_limit=2))
        await db.commit()
    low, best, middle = [await judged(n, score) for n, score in ((1, 50), (2, 90), (3, 70))]
    await switch(auto_pick=True, enabled=True)
    queue.engine._form_lock = asyncio.Lock()
    await queue.tick()
    found = await rows()
    assert [row.job_match_id for row in found] == [best, middle]
    assert all(row.auto_picked for row in found) and queue.filled == [link(2)]
    await queue.tick()  # The filled form waits for the owner: it uses nothing of the limit.
    assert [row.job_match_id for row in await rows()] == [best, middle, low]


@pytest.mark.parametrize("option", [
    dict(auto_pick=False), dict(auto_pick=True, paused=True), dict(auto_pick=True, enabled=False),
])
async def test_nothing_is_picked_without_the_option_or_while_paused(
    queue, always, option  # noqa: F811
):
    await judged(1, 90)
    await switch(**option)
    await queue.tick()
    assert await rows() == [] and queue.filled == []


async def test_open_jobs_that_nobody_touched_are_picked_apply_first_before_maybe(always):
    good, maybe = await judged(1, 60), await judged(2, 95, triage="maybe")
    for number, more in enumerate((
        dict(triage="skip"), dict(triage="title_only"), dict(triage=None),
        dict(triage="closed"), dict(owner_label="reject"), dict(digest="older criteria"),
        dict(status="skipped"), dict(status="applied"),
    ), start=10):
        await judged(number, 95, **more)
    done = await judged(30, 95)
    async with AsyncSessionLocal() as db:
        db.add(Application(job_match_id=done, method="manual", status="cancelled"))
        await db.commit()
    taken = await judged(31, 95)
    async with AsyncSessionLocal() as db:
        db.add(PrepareRequest(job_match_id=taken, apply_url=link(31), host="x", status="closed"))
        await db.commit()
    # Without a link, on a site JobPilot does not use, or the same posting under another job.
    await judged(32, 95, url="https://www.linkedin.com/jobs/view/1")
    async with AsyncSessionLocal() as db:
        job = await db.get(Job, (await db.get(JobMatch, await judged(33, 95))).job_id)
        job.url = job.apply_url = ""
        await db.commit()
        assert await autopilot.pick(db, 5) == 2
    assert [row.job_match_id for row in await rows() if row.status == "queued"] == [good, maybe]


@pytest.mark.parametrize("extra, app_status, hours_ago, offered, event, target_id", [
    (False, "cancelled", 2, True, "attempt_failed", None),
    (False, "needs_verification", 2, False, "attempt_failed", None),
    (True, "cancelled", 2, False, "attempt_failed", None),
    (False, "cancelled", 5 / 60, False, "attempt_failed", None),
    (False, "cancelled", 2, False, "cancelled", None),
    (False, "cancelled", 2, False, "attempt_failed", "T"),
])
async def test_a_failed_form_is_offered_once_after_an_hour(
    extra, app_status, hours_ago, offered, event, target_id
):
    match = await judged(1, 90)
    async with AsyncSessionLocal() as db:
        finished = naive_utc_now() - timedelta(hours=hours_ago)
        db.add(PrepareRequest(job_match_id=match, apply_url=link(1), host="x",
                              status="failed", finished_at=finished, target_id=target_id))
        if extra:  # A second, closed request: the retry already happened.
            db.add(PrepareRequest(job_match_id=match, apply_url=link(1), host="x",
                                  status="closed", finished_at=finished))
        application = Application(job_match_id=match, method="manual", status=app_status)
        db.add(application)
        await db.flush()
        db.add(ApplicationEvent(application_id=application.id, event_type=event))
        await db.commit()
    async with AsyncSessionLocal() as db:
        assert (match in await autopilot.candidates(db)) is offered


async def test_a_job_that_the_filters_reject_now_is_not_a_candidate():
    async with AsyncSessionLocal() as db:  # A job without a match: job and match ids differ.
        db.add(make_job(url=link(9), company="Unmatched"))
        await db.commit()
    kept, excluded = await judged(1, 90), await judged(2, 80)
    async with AsyncSessionLocal() as db:
        row = await db.get(JobMatch, excluded)
        (await db.get(Job, row.job_id)).company = "Excluded"
        assert row.job_id != excluded
        db.add(SearchSettings(id=1, keywords={}, excluded_companies={"items": ["Excluded"]}))
        await db.commit()
        assert await autopilot.candidates(db) == [kept]


async def test_a_queued_picked_job_excluded_by_a_filter_is_withdrawn():
    match = await judged(1, 90)
    async with AsyncSessionLocal() as db:
        assert await autopilot.pick(db, 1) == 1
        row = await db.get(JobMatch, match)
        (await db.get(Job, row.job_id)).company = "Excluded"
        db.add(SearchSettings(id=1, keywords={}, excluded_companies={"items": ["Excluded"]}))
        await db.commit()
    async with AsyncSessionLocal() as db:
        assert await autopilot.candidates(db) == []
        assert (await autopilot.left_to_pick(db))[0] == 0
        await autopilot.withdraw(db)
    assert await rows() == []


async def test_a_pressed_form_is_not_offered_even_when_the_newest_event_is_a_failure():
    match = await judged(1, 90)
    async with AsyncSessionLocal() as db:
        finished = naive_utc_now() - timedelta(hours=2)
        db.add(PrepareRequest(job_match_id=match, apply_url=link(1), host="x",
                              status="failed", finished_at=finished, target_id=None))
        application = Application(job_match_id=match, method="manual", status="cancelled")
        db.add(application)
        await db.flush()
        db.add(ApplicationEvent(application_id=application.id, event_type=autopilot.PRESSED,
                                event_date=finished))
        db.add(ApplicationEvent(application_id=application.id, event_type="attempt_failed",
                                event_date=naive_utc_now() - timedelta(hours=1)))
        await db.commit()
    async with AsyncSessionLocal() as db:
        assert match not in await autopilot.candidates(db)


async def test_a_withdrawn_retry_is_offered_again_when_the_match_returns_to_apply():
    match = await judged(1, 90)
    async with AsyncSessionLocal() as db:
        finished = naive_utc_now() - timedelta(hours=2)
        db.add(PrepareRequest(job_match_id=match, apply_url=link(1), host="x",
                              status="failed", finished_at=finished, target_id=None))
        application = Application(job_match_id=match, method="manual", status="cancelled")
        db.add(application)
        await db.flush()
        db.add(ApplicationEvent(application_id=application.id, event_type="attempt_failed"))
        await db.commit()
    async with AsyncSessionLocal() as db:
        assert await autopilot.pick(db, 1) == 1
    assert any(row.status == "queued" for row in await rows())
    async with AsyncSessionLocal() as db:
        (await db.get(JobMatch, match)).triage = "maybe"
        await db.commit()
        await autopilot.withdraw(db)
    assert any(row.status == "queued" for row in await rows())
    async with AsyncSessionLocal() as db:
        (await db.get(JobMatch, match)).triage = "skip"
        await db.commit()
        await autopilot.withdraw(db)
    assert not any(row.status == "queued" for row in await rows())
    async with AsyncSessionLocal() as db:
        (await db.get(JobMatch, match)).triage = "apply"
        await db.commit()
        assert match in await autopilot.candidates(db)


@pytest.mark.parametrize("verdict, said", [
    ("apply", ""), ("maybe", ""), ("skip", "rejected"), ("closed", "rejected"),
])
async def test_a_picked_job_is_sent_unless_it_was_rejected_or_closed_since(
    always, verdict, said
):
    await switch()
    match = await judged(1, 60, triage=verdict)
    async with AsyncSessionLocal() as db:
        application = Application(job_match_id=match, method="auto", status="pending",
                                  quota_reserved_at=naive_utc_now())
        db.add(application)
        await db.flush()
        request = PrepareRequest(job_match_id=match, application_id=application.id,
                                 apply_url=link(1), host="x", status="filling", auto_picked=True)
        db.add(request)
        await db.commit()
    answer = await autopilot.before_click(
        request.id, accepted=[], written=False, verified=True, record=False)
    assert (said in answer if said else not answer), answer


async def test_a_try_without_a_form_model_does_not_count_as_the_retry():
    match = await judged(1, 90)
    finished = naive_utc_now() - timedelta(hours=2)

    async def tried(*reasons):
        async with AsyncSessionLocal() as db:
            await db.execute(delete(PrepareRequest))
            for reason in reasons:
                db.add(PrepareRequest(job_match_id=match, apply_url=link(1), host="x",
                                      status="closed", finished_at=finished, reason=reason))
                await db.flush()
            (await db.scalars(select(PrepareRequest).order_by(
                PrepareRequest.id.desc()))).first().status = "failed"
            await db.commit()
            return match in await autopilot.candidates(db)

    silent = f"Stopped: {prepare.NO_ANSWER} first: limit reached."
    assert await tried(silent, silent, "broken page")
    assert await tried("broken page", silent)
    assert not await tried("broken page", silent, "broken page")
    assert not await tried(*[silent] * autopilot.MODEL_TRIES)


async def test_one_posting_under_two_company_names_is_picked_once():
    first, second = await judged(1, 90), await judged(2, 80)
    async with AsyncSessionLocal() as db:
        for number, match in enumerate((first, second)):
            job = await db.get(Job, (await db.get(JobMatch, match)).job_id)
            job.title, job.location, job.company = "Analyst", "Paris, France", f"Company {number}"
            job.description = "The same long text of one posting. " * 5
        await db.commit()
        assert await autopilot.candidates(db) == [first]
        db.add(Application(job_match_id=first, method="auto", status="applied"))
        await db.commit()
        assert await autopilot.candidates(db) == []


async def test_closing_the_failed_form_takes_its_queued_retry_away():
    match = await judged(1, 90)
    async with AsyncSessionLocal() as db:
        db.add(PrepareRequest(job_match_id=match, apply_url=link(1), host="x", status="failed",
                              finished_at=naive_utc_now() - timedelta(hours=2)))
        await db.commit()
        assert await autopilot.pick(db, 1) == 1
        old = await db.scalar(select(PrepareRequest).where(PrepareRequest.status == "failed"))
        await prepare.close(db, old, None)
        assert await autopilot.candidates(db) == []
    assert [row.status for row in await rows()] == ["closed"]


async def test_picked_jobs_wait_while_picking_is_off_and_the_owners_go_first(always):
    picked, own = await judged(1, 90), await judged(2, 50)
    async with AsyncSessionLocal() as db:
        await prepare.enqueue(db, [picked], {}, auto_picked=True)
    await switch(auto_pick=False)
    row, pause = await next_at()
    assert row is None and pause.reason == "autopilot"
    await switch(auto_pick=True)
    assert (await next_at())[0].job_match_id == picked
    await enqueue([own])
    assert (await next_at())[0].job_match_id == own
    # The owner asks for the picked one himself: from now on it is his.
    await enqueue([picked])
    assert not any(row.auto_picked for row in await rows())


async def test_no_form_model_pauses_autopilot_picks_but_not_the_owners(always):
    (past,) = await seed("https://past.example/past")
    finished = naive_utc_now() - timedelta(minutes=5)
    async with AsyncSessionLocal() as db:
        request = PrepareRequest(
            job_match_id=past, apply_url="https://past.example/past", host="past.example",
            status="failed", reason=prepare.NO_ANSWER, started_at=finished, finished_at=finished)
        db.add(request)
        await db.flush()
        finished_id = request.id
        await db.commit()
    picked, own = await judged(1, 90), await judged(2, 50)
    await switch(auto_pick=True)
    async with AsyncSessionLocal() as db:
        await prepare.enqueue(db, [picked], {}, auto_picked=True)
    row, pause = await next_at()
    assert row is None and pause.reason == "form_model"
    assert pause.until > naive_utc_now() + timedelta(minutes=20)
    await enqueue([own])
    row, pause = await next_at()
    assert pause is None and row is not None and row.job_match_id == own
    own_row = next(r for r in await rows() if r.job_match_id == own)
    async with AsyncSessionLocal() as db:
        (await db.get(PrepareRequest, finished_id)).finished_at = (
            naive_utc_now() - timedelta(minutes=31))
        await db.delete(await db.get(PrepareRequest, own_row.id))
        await db.commit()
    row, pause = await next_at()
    assert pause is None and row is not None and row.job_match_id == picked


async def test_after_a_silent_form_the_next_one_waits_until_a_model_answers(
        always, queue, monkeypatch):  # noqa: F811
    """A used-up allowance lasts for hours: each form would open a page and use up one of today."""
    from backend.applier.harness import form_config
    from backend.llm.base import LLMCallFailed

    model = AsyncMock()
    model.complete_json.side_effect = LLMCallFailed("limit reached")
    monkeypatch.setattr(form_config, "usable_models", lambda config: ([model], ""))
    monkeypatch.setattr(prepare, "_models_asked_after", 0.0)
    await ended("past.example", seconds_ago=3600)
    async with AsyncSessionLocal() as db:
        await db.execute(update(PrepareRequest).values(status="failed", reason=prepare.NO_ANSWER))
        await db.commit()
    picked = await judged(1, 90)
    await switch(auto_pick=True)
    async with AsyncSessionLocal() as db:
        await prepare.enqueue(db, [picked], {}, auto_picked=True)
    for _ in range(3):
        await queue.tick()
    assert queue.filled == [] and model.complete_json.await_count == 1
    async with AsyncSessionLocal() as db:
        assert (await prepare.pause_now(db)).reason == "form_model"
        assert await prepare._attempts_today(db) <= 1  # only the one that met the silence
    monkeypatch.setattr(prepare, "_models_asked_after", 0.0)  # half an hour later
    model.complete_json.side_effect = None
    model.complete_json.return_value = {"ready": True}
    await queue.tick()
    assert queue.filled == [link(1)]


@pytest.mark.parametrize("changes, hours, sent, wanted", [
    ({}, True, 0, True),
    ({}, False, 0, False),  # the night
    ({"paused": True}, True, 0, False),
    ({"auto_pick": False}, True, 0, False),
    ({}, True, 1, False),  # the limit of the day is reached
])
async def test_the_computer_stays_awake_while_a_form_can_still_start_today(
        monkeypatch, changes, hours, sent, wanted):
    monkeypatch.setattr(autopilot, "opens_at", lambda state, now: None if hours else now)
    await switch(**{"auto_pick": True} | changes)
    async with AsyncSessionLocal() as db:
        db.add(SearchSettings(id=1, keywords={}, daily_limit=1))
        await db.commit()
    if sent:
        await judged_and_sent()
    async with AsyncSessionLocal() as db:
        assert await prepare._day_goes_on(db) is wanted
        monkeypatch.setattr(settings, "ATTEMPTS_PER_DAY_MAX", 0)
        assert not await prepare._day_goes_on(db)


async def test_a_tick_keeps_the_computer_awake_and_goes_on_when_that_fails(always, monkeypatch):
    await switch(auto_pick=True)
    hold, tick = AsyncMock(side_effect=RuntimeError("no desktop")), AsyncMock()
    monkeypatch.setattr(prepare, "keep_awake", hold)
    monkeypatch.setattr(prepare, "_tick", tick)
    await prepare.prepare_tick()
    hold.assert_awaited_once_with(True)
    tick.assert_awaited_once()


async def judged_and_sent():
    match = await judged(1, 90)
    async with AsyncSessionLocal() as db:
        db.add(Application(job_match_id=match, method="auto", status="applied",
                           applied_at=naive_utc_now()))
        await db.commit()


# ── Tabs ──────────────────────────────────────────────────────────────────────


async def waiting(count, hours, status="awaiting_submission"):
    return [await ended(f"wait{n}.example", seconds_ago=3600 * hours + 600 * (count - n),
                        status="needs_owner", application=status) for n in range(count)]


async def test_autopilot_goes_on_with_more_waiting_tabs_but_not_without_end(always):
    await waiting(5, 1)
    await enqueue(await seed(link(1)))
    assert (await next_at())[1].reason == "tabs"
    await switch()
    assert (await next_at())[0] is not None
    await waiting(1, 1)
    assert (await next_at())[1].reason == "tabs"


async def test_interrupted_forms_do_not_stop_autopilot_for_ever(
    queue, always, monkeypatch  # noqa: F811
):
    monkeypatch.setattr(prepare, "close_tab", AsyncMock(return_value=True))
    for number in range(6):
        await ended(f"cut{number}.example", seconds_ago=3600 * 30, status="failed",
                    application="needs_verification")
    await switch()
    await enqueue(await seed(link(1)))
    await queue.tick()
    assert queue.filled == [link(1)]
    assert {a.status for a in await rows(Application)} >= {"needs_verification"}


@pytest.mark.parametrize("change", [
    dict(owner_label="reject"), dict(status="skipped"), dict(triage="closed"),
    dict(triage="skip"), dict(criteria_hash="newer"),
])
async def test_a_picked_job_that_is_not_wanted_any_more_is_taken_back(
    queue, always, change  # noqa: F811
):
    match = await judged(1, 90)
    await switch(auto_pick=True)
    async with AsyncSessionLocal() as db:
        assert await autopilot.pick(db, 1) == 1
        for name, value in change.items():
            setattr(await db.get(JobMatch, match), name, value)
        await db.commit()
    await queue.tick()
    assert queue.filled == [] and await rows() == []


async def test_young_tabs_and_open_tabs_that_do_not_close_are_not_ended(
    queue, always, monkeypatch  # noqa: F811
):
    await waiting(2, 1)
    async with AsyncSessionLocal() as db:
        await db.execute(update(PrepareRequest).values(auto_picked=True))
        await db.commit()
    await switch()
    monkeypatch.setattr(prepare, "LEFT_OPEN", timedelta(hours=3))
    await queue.tick()
    assert {row.status for row in await rows()} == {"needs_owner"}
    monkeypatch.setattr(prepare, "LEFT_OPEN", timedelta(0))
    monkeypatch.setattr(prepare, "close_tab", AsyncMock(return_value=False))
    await queue.tick()
    assert {row.status for row in await rows()} == {"needs_owner"}


async def test_alerts_hold_counts_only(queue, always, monkeypatch):  # noqa: F811
    sent = AsyncMock(return_value=True)
    monkeypatch.setattr("backend.monitor.notify.notify_text", sent)
    monkeypatch.setattr(settings, "NTFY_URL", "https://ntfy.invalid/x")

    class Noon(datetime):
        @classmethod
        def now(cls, tz=None):
            return super().now(tz).replace(hour=12)

    monkeypatch.setattr(prepare, "datetime", Noon)
    await waiting(2, 1)
    await switch(auto_pick=True)
    await queue.tick()
    sent.assert_awaited_once()
    assert sent.await_args.args == ("JobPilot", "2 forms to finish")
