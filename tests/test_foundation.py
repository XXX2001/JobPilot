"""Foundation contracts shared by the shortlist, form driver and prepare queue."""

from datetime import date
from unittest.mock import AsyncMock, Mock

import pytest
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from starlette.testclient import TestClient

from backend import database
from backend.config import Settings, settings
from backend.models import Job, JobMatch, SearchSettings
from backend.utils.time import naive_utc_now


async def _seed_matches():
    async with database.AsyncSessionLocal() as db:
        job = Job(
            title="Lab engineer",
            company="Example Labs",
            url="https://example.com/job",
            dedup_hash="foundation-job",
        )
        db.add(job)
        await db.flush()
        matches = [
            JobMatch(job_id=job.id, score=75, batch_date=date(2026, 12, day)) for day in (26, 27)
        ]
        db.add_all(matches)
        await db.commit()
        return [match.id for match in matches]


async def test_form_driver_is_off_without_confirmation(monkeypatch):
    from backend.applier.harness.form_config import form_driver_enabled, load_form_config
    from backend.models import FormModelSetting

    factory = Mock(wraps=database.AsyncSessionLocal)
    monkeypatch.setattr(database, "AsyncSessionLocal", factory)
    monkeypatch.setattr(settings, "DECISION_MODEL_URL", "")
    assert (await load_form_config()).mode == "off"
    assert await form_driver_enabled() is False
    async with database.AsyncSessionLocal() as db:
        row = FormModelSetting(
            mode="auto", url="https://example.com/v1", model="test-model", plain_http_ok=True
        )
        db.add(row)
        await db.commit()
        assert (await load_form_config()).mode == "off"
        assert await form_driver_enabled() is False
        row.confirmed_at = naive_utc_now()
        await db.commit()
        config = await load_form_config()
        assert (config.mode, config.url, config.model, config.plain_http_ok) == (
            "auto",
            "https://example.com/v1",
            "test-model",
            True,
        )
        assert await form_driver_enabled() is True
        await db.delete(row)
        await db.commit()
    monkeypatch.setattr(settings, "DECISION_MODEL_URL", "https://example.com/decision")
    assert (await load_form_config()).mode == "off"
    assert await form_driver_enabled() is True
    assert factory.call_count > 1


@pytest.mark.parametrize("status", ["queued", "filling", "ready", "needs_owner"])
async def test_second_active_prepare_request_is_refused(status):
    from backend.models import PrepareRequest

    first, other = await _seed_matches()
    async with database.AsyncSessionLocal() as db:
        for state in ("failed", "closed", status):
            db.add(
                PrepareRequest(
                    job_match_id=first,
                    apply_url="https://example.com/apply",
                    host="example.com",
                    status=state,
                )
            )
        db.add(
            PrepareRequest(
                job_match_id=other, apply_url="https://example.com/other", host="example.com"
            )
        )
        await db.commit()
        for next_state in ("queued", "filling", "ready", "needs_owner"):
            with pytest.raises(IntegrityError, match="prepare_requests.job_match_id"):
                async with db.begin_nested():
                    db.add(
                        PrepareRequest(
                            job_match_id=first,
                            apply_url="https://example.com/apply",
                            host="example.com",
                            status=next_state,
                        )
                    )
                    await db.flush()


@pytest.mark.parametrize(
    ("table", "column", "value", "constraint"),
    [
        ("job_matches", "triage", "bad", "ck_job_matches_triage"),
        ("job_matches", "owner_label", "bad", "ck_job_matches_owner_label"),
        ("stored_answers", "answer_class", "bad", "ck_stored_answers_class"),
        ("open_questions", "kind", "bad", "ck_open_questions_kind"),
        ("open_questions", "status", "bad", "ck_open_questions_status"),
        ("prepare_requests", "status", "bad", "ck_prepare_requests_status"),
        ("form_model_settings", "mode", "bad", "ck_form_model_settings_mode"),
        ("form_model_settings", "id", 2, "ck_form_model_settings_single_row"),
    ],
)
async def test_new_checks_reject_invalid_values(table, column, value, constraint):
    from backend.models import FormModelSetting, OpenQuestion, PrepareRequest, StoredAnswer

    match_id, _ = await _seed_matches()
    async with database.AsyncSessionLocal() as db:
        db.add_all(
            [
                StoredAnswer(
                    meaning="name", value="Alex Example", answer_class="fact", source="owner"
                ),
                OpenQuestion(job_match_id=match_id, question="May we contact you?", kind="consent"),
                PrepareRequest(
                    job_match_id=match_id, apply_url="https://example.com/apply", host="example.com"
                ),
                FormModelSetting(),
            ]
        )
        await db.commit()
        with pytest.raises(IntegrityError, match=constraint):
            if column == "id":
                await db.execute(text("INSERT INTO form_model_settings (id) VALUES (2)"))
            else:
                await db.execute(text(f"UPDATE {table} SET {column} = :value"), {"value": value})


async def test_nullable_json_none_is_sql_null():
    match_id, _ = await _seed_matches()
    async with database.AsyncSessionLocal() as db:
        match = await db.get(JobMatch, match_id)
        match.triage_missing = None
        db.add(SearchSettings(keywords={}, criteria=None))
        await db.commit()
        assert (
            await db.execute(
                text("SELECT triage_missing IS NULL FROM job_matches WHERE id = :id"),
                {"id": match_id},
            )
        ).scalar_one() == 1
        assert (
            await db.execute(text("SELECT criteria IS NULL FROM search_settings"))
        ).scalar_one() == 1


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("", ()),
        ("  ", ()),
        ("linkedin,indeed", ("linkedin", "indeed")),
        ("linkedin,", ("linkedin",)),
        (" LinkedIn , indeed, LINKEDIN ", ("linkedin", "indeed")),
    ],
)
def test_signed_in_sites_environment(monkeypatch, value, expected):
    monkeypatch.setenv("SIGNED_IN_SITES", value)
    assert Settings(_env_file=None).SIGNED_IN_SITES == expected


def test_signed_in_sites_unknown_refused(monkeypatch):
    monkeypatch.setenv("SIGNED_IN_SITES", "linkedin,unknown")
    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_foundation_defaults(monkeypatch):
    defaults = {
        "FORM_MODEL_API_KEY": None,
        "LINKEDIN_READER_ENABLED": False,
        "SIGNED_IN_SITES": (),
        "FORM_WORK_SECONDS": 900,
        "FORM_MODEL_CALLS": 90,
        "WAITING_TABS_MAX": 3,
        "SAME_HOST_GAP_SECONDS": (480, 720),
        "OTHER_HOST_GAP_SECONDS": 90,
        "SHORTLIST_TICK_SECONDS": 120,
        "PREPARE_TICK_SECONDS": 15,
    }
    for name in defaults:
        monkeypatch.delenv(name, raising=False)
    config = Settings(_env_file=None)
    for name, value in defaults.items():
        assert getattr(config, name) == value


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("480,720", (480, 720)),
        (" 0, 0 ", (0, 0)),
        ("", (480, 720)),
        ("  ", (480, 720)),
    ],
)
def test_gap_environment(monkeypatch, value, expected):
    monkeypatch.setenv("SAME_HOST_GAP_SECONDS", value)
    assert Settings(_env_file=None).SAME_HOST_GAP_SECONDS == expected


@pytest.mark.parametrize("value", ["-1,2", "3,2", "1", "1,2,3", "low,high"])
def test_invalid_gap_refused(monkeypatch, value):
    monkeypatch.setenv("SAME_HOST_GAP_SECONDS", value)
    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_the_signed_in_reads_have_their_own_gap_and_daily_number(monkeypatch):
    for name in ("CHROME_READ_GAP_SECONDS", "CHROME_READ_DAILY"):
        monkeypatch.delenv(name, raising=False)
    config = Settings(_env_file=None)
    assert (config.CHROME_READ_GAP_SECONDS, config.CHROME_READ_DAILY) == ((120, 300), 150)
    monkeypatch.setenv("CHROME_READ_GAP_SECONDS", " ")
    assert Settings(_env_file=None).CHROME_READ_GAP_SECONDS == (120, 300)  # its own default
    monkeypatch.setenv("CHROME_READ_GAP_SECONDS", "60,90")
    monkeypatch.setenv("CHROME_READ_DAILY", "0")  # the switch: no read in the Chrome
    config = Settings(_env_file=None)
    assert (config.CHROME_READ_GAP_SECONDS, config.CHROME_READ_DAILY) == ((60, 90), 0)
    monkeypatch.setenv("CHROME_READ_GAP_SECONDS", "300,120")
    with pytest.raises(ValidationError):
        Settings(_env_file=None)


@pytest.mark.parametrize("sequence", [tuple, list])
def test_settings_accept_python_sequences(sequence):
    config = Settings(
        _env_file=None,
        SIGNED_IN_SITES=sequence([" Indeed ", "indeed"]),
        SAME_HOST_GAP_SECONDS=sequence([1, 2]),
    )
    assert config.SIGNED_IN_SITES == ("indeed",)
    assert config.SAME_HOST_GAP_SECONDS == (1, 2)


def test_empty_form_model_api_key_is_none(monkeypatch):
    monkeypatch.setenv("FORM_MODEL_API_KEY", "")
    assert Settings(_env_file=None).FORM_MODEL_API_KEY is None


@pytest.mark.parametrize("enabled", [False, True])
@pytest.mark.parametrize("seconds", [45, 0, -5])
def test_lifespan_registers_foundation_jobs(monkeypatch, enabled, seconds):
    from apscheduler.schedulers.asyncio import AsyncIOScheduler

    from backend.applier import prepare
    from backend.main import app
    from backend.monitor import shortlist

    monkeypatch.setattr(settings, "MONITOR_ENABLED", enabled)
    monkeypatch.setattr(settings, "MONITOR_TICK_SECONDS", 86400)
    monkeypatch.setattr(settings, "SHORTLIST_TICK_SECONDS", seconds)
    monkeypatch.setattr(settings, "PREPARE_TICK_SECONDS", seconds)
    # Inspect registration without allowing even a clamped one-second tick to run.
    start = AsyncIOScheduler.start
    monkeypatch.setattr(AsyncIOScheduler, "start", lambda self: start(self, paused=True))
    with TestClient(app) as client:
        scheduler = client.app.state.scheduler
        job = scheduler.get_job("prepare_tick")
        assert job is not None and job.func is prepare.prepare_tick
        assert job.trigger.interval.total_seconds() == max(1, seconds)
        assert job.max_instances == 1 and job.coalesce is True
        job = scheduler.get_job("shortlist_tick")
        # The same tick in both modes: it waits for saved criteria.
        assert job is not None and job.func is shortlist.shortlist_tick
        assert job.trigger.interval.total_seconds() == max(1, seconds)
        assert job.max_instances == 1 and job.coalesce is True


def test_startup_marks_interrupted_after_sweep(monkeypatch):
    from backend.applier import prepare, recorder
    from backend.main import app

    calls = []

    async def sweep(db):
        calls.append(("sweep", db))

    async def mark(db):
        calls.append(("mark", db))
        return 0

    monkeypatch.setattr(recorder, "sweep_stale_pending", sweep)
    monkeypatch.setattr(prepare, "mark_interrupted", mark)
    with TestClient(app):
        assert [name for name, _ in calls] == ["sweep", "mark"]
        assert calls[0][1] is calls[1][1]


def test_mark_interrupted_failure_aborts_startup(monkeypatch):
    from backend.applier import prepare
    from backend.main import app

    monkeypatch.setattr(
        prepare, "mark_interrupted", AsyncMock(side_effect=RuntimeError("interrupted check failed"))
    )
    with pytest.raises(RuntimeError, match="interrupted check failed"):
        with TestClient(app):
            pass


@pytest.mark.parametrize("value", [["unknown"], [None], [1]])
def test_invalid_signed_in_site_list_is_validation_error(value):
    with pytest.raises(ValidationError):
        Settings(_env_file=None, SIGNED_IN_SITES=value)
