"""T2a — Alembic is in sync with the models (no autogenerate diff)."""
from __future__ import annotations

import sqlite3
from contextlib import closing

import pytest
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from sqlalchemy import CheckConstraint, create_engine, inspect, text

from alembic import command
from backend.config import PROJECT_ROOT
from backend.models import Base
from backend.scraping.deduplicator import dedup_key


def _alembic_config(db_url: str) -> Config:
    cfg = Config(str(PROJECT_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(PROJECT_ROOT / "alembic"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    return cfg


def _checks(constraints) -> dict[str, str]:
    return {name: "".join(rule.split()) for name, rule in constraints if name}


def test_the_migrations_make_the_database_of_the_models(tmp_path):
    """Columns, NULL, keys, indexes and CHECK rules: a database that grew is a new one."""
    command.upgrade(_alembic_config(f"sqlite+aiosqlite:///{tmp_path}/head.db"), "head")
    engine = create_engine(f"sqlite:///{tmp_path}/head.db")
    with engine.connect() as conn:
        assert compare_metadata(MigrationContext.configure(conn), Base.metadata) == []
        # Alembic does not compare these.
        for table in Base.metadata.sorted_tables:
            stored = _checks((check["name"], check["sqltext"])
                             for check in inspect(conn).get_check_constraints(table.name))
            assert stored == _checks((rule.name, str(rule.sqltext)) for rule in table.constraints
                                     if isinstance(rule, CheckConstraint)), table.name
    engine.dispose()


def test_rows_from_before_the_rules_are_repaired_and_kept(tmp_path):
    """An old database can hold aliases, doubles and NULL that the rules of today refuse."""
    cfg = _alembic_config(f"sqlite+aiosqlite:///{tmp_path}/old.db")
    command.upgrade(cfg, "e5a65a3427cf")
    with closing(sqlite3.connect(tmp_path / "old.db")) as conn:
        conn.executescript("""
            INSERT INTO job_sources (id, name, type, enabled, created_at)
                VALUES (1, 'dup', 'rss', 1, '2026-05-01'), (2, 'dup', 'rss', 1, '2026-05-01');
            INSERT INTO jobs (id, source_id, title, company, location, url, scraped_at, dedup_hash)
                VALUES (1, 2, 'Engineer', 'Acme', 'Paris', 'https://a.test/1', '2026-05-01', NULL),
                       (2, 1, 'Dev', 'Globex', NULL, 'https://a.test/2', '2026-05-01', NULL);
            INSERT INTO job_matches (id, job_id, score, status, batch_date, matched_at)
                VALUES (10, 1, 0.5, 'new', '2026-05-31', '2026-05-31'),
                       (11, 1, 0.9, 'new', '2026-05-31', '2026-05-31');
            INSERT INTO tailored_documents (id, job_match_id, doc_type, created_at)
                VALUES (1, 10, 'cv', '2026-05-31'), (2, NULL, 'cv', '2026-05-31');
            INSERT INTO applications (id, method, status, job_match_id, created_at)
                VALUES (1, 'manual', 'manual', 10, '2026-05-31'),
                       (2, 'auto', 'pending', NULL, '2026-05-31');
        """)
    command.upgrade(cfg, "head")
    with closing(sqlite3.connect(tmp_path / "old.db")) as conn:
        def rows(sql):
            return conn.execute(sql).fetchall()

        # One source and one match of each double stay, and what hung on the other moves over.
        assert rows("SELECT id FROM job_sources WHERE name = 'dup'") == [(1,)]
        assert rows("SELECT source_id, dedup_hash FROM jobs ORDER BY id") == [
            (1, dedup_key("Acme", "Engineer", "Paris")), (1, dedup_key("Globex", "Dev", None))]
        assert rows("SELECT id FROM job_matches") == [(11,)]
        assert rows("SELECT id, job_match_id FROM tailored_documents") == [(1, 11)]
        assert rows("SELECT method, status, job_match_id FROM applications ORDER BY id") == [
            ("manual", "applied", 11), ("manual", "pending", None)]


def test_w04_backfills_pdf_hash_for_existing_documents(tmp_path, monkeypatch):
    """Upgrading an old-schema DB hashes PDFs that exist; missing/invalid stay NULL."""
    import hashlib

    from sqlalchemy import text

    from backend.config import settings

    monkeypatch.setattr(settings, "jobpilot_data_dir", str(tmp_path))
    good = tmp_path / "cvs" / "1_x" / "cv.pdf"
    good.parent.mkdir(parents=True)
    from tests.pdfs import real_pdf

    good.write_bytes(real_pdf("hello"))
    (tmp_path / "bad.pdf").write_bytes(b"not a pdf")

    db = tmp_path / "old.db"
    cfg = _alembic_config(f"sqlite+aiosqlite:///{db}")
    command.upgrade(cfg, "t2b4_indexes")
    eng = create_engine(f"sqlite:///{db}")
    with eng.begin() as c:
        c.execute(text("INSERT INTO jobs (id, title, company, url, dedup_hash, scraped_at) VALUES (1, 't', 'c', 'u', 'h', '2026-01-01')"))
        c.execute(text("INSERT INTO job_matches (id, job_id, score, status, matched_at) VALUES (1, 1, 50, 'new', '2026-01-01')"))
        for i, p in enumerate(["cvs/1_x/cv.pdf", str(tmp_path / "bad.pdf"), "cvs/gone.pdf"], 1):
            c.execute(
                text("INSERT INTO tailored_documents (id, job_match_id, doc_type, pdf_path, created_at) VALUES (:i, 1, 'cv', :p, '2026-01-01')"),
                {"i": i, "p": p},
            )
    command.upgrade(cfg, "head")
    with eng.connect() as c:
        hashes = dict(c.execute(text("SELECT id, pdf_sha256 FROM tailored_documents")).fetchall())
    eng.dispose()
    assert hashes == {1: hashlib.sha256(good.read_bytes()).hexdigest(), 2: None, 3: None}


def test_w06_marks_existing_applied_rows_legacy_unknown(tmp_path):
    """Historical applied rows keep their status/timestamp; provenance becomes legacy_unknown."""
    from sqlalchemy import text

    db = tmp_path / "w06.db"
    cfg = _alembic_config(f"sqlite+aiosqlite:///{db}")
    command.upgrade(cfg, "w05_document_operations")
    eng = create_engine(f"sqlite:///{db}")
    with eng.begin() as c:
        c.execute(text(
            "INSERT INTO applications (id, method, status, applied_at, created_at) VALUES "
            "(1, 'manual', 'applied', '2026-01-02', '2026-01-01'), (2, 'manual', 'pending', NULL, '2026-01-01')"
        ))
    command.upgrade(cfg, "head")
    with eng.begin() as c:
        rows = dict(c.execute(text("SELECT id, confirmation_source FROM applications")).fetchall())
        applied_at = c.execute(text("SELECT applied_at FROM applications WHERE id = 1")).scalar()
        c.execute(text(
            "INSERT INTO applications (method, status, created_at) VALUES ('manual', 'awaiting_submission', '2026-01-03')"
        ))
    eng.dispose()
    assert rows == {1: "legacy_unknown", 2: None}
    assert str(applied_at).startswith("2026-01-02")


def test_n01_preserves_filled_a01_upgrade_and_downgrade(tmp_path):
    """Adding shortlist columns never copies parent tables or loses their children."""
    from datetime import date, datetime

    from sqlalchemy import MetaData, inspect
    from sqlalchemy.exc import IntegrityError

    db = tmp_path / "foundation.db"
    cfg = _alembic_config(f"sqlite+aiosqlite:///{db}")
    command.upgrade(cfg, "a01_job_site_accounts")
    eng = create_engine(f"sqlite:///{db}")
    metadata = MetaData()
    metadata.reflect(eng)
    now = datetime(2026, 12, 26, 10, 30)
    rows = {
        "job_sources": dict(
            id=1,
            name="example-board",
            type="api",
            url="https://example.com",
            config={"region": "test"},
            prompt_template="Find lab jobs",
            enabled=True,
            last_scraped_at=now,
            created_at=now,
            poll_interval_s=300,
            next_poll_at=now,
            etag="test-tag",
            fail_count=2,
            last_error="test failure",
            window_hours=24,
            first_polled_at=now,
        ),
        "jobs": dict(
            id=1,
            source_id=1,
            external_id="test-job-1",
            title="Lab engineer",
            company="Example Labs",
            location="Example City",
            country="FR",
            salary_text="40000-50000",
            salary_min=40000,
            salary_max=50000,
            description="Maintain lab equipment",
            requirements={"skills": ["testing"]},
            benefits={"leave": 30},
            url="https://example.com/job",
            apply_url="https://example.com/apply",
            apply_method="assisted",
            posted_at=now,
            scraped_at=now,
            dedup_hash="filled-a01-job",
            raw_data={"active": True},
            first_seen_at=now,
            last_seen_at=now,
        ),
        "job_matches": dict(
            id=1,
            job_id=1,
            score=82.5,
            keyword_hits={"lab": 2},
            score_basis="test-basis",
            provisional=True,
            location_unverified=True,
            status="selected",
            batch_date=date(2026, 12, 26),
            matched_at=now,
            gap_severity=0.2,
            ats_score=85.0,
            fit_assessment_json={"fit": "good"},
        ),
        "applications": dict(
            id=1,
            job_match_id=1,
            method="assisted",
            status="applied",
            applied_at=now,
            quota_reserved_at=now,
            notes="Reviewed by Alex Example",
            confirmation_source="user",
            confirmation_evidence="Owner confirmed",
            error_log="Earlier attempt stopped",
            created_at=now,
            last_correspondence_at=now,
        ),
        "application_events": dict(
            id=1,
            application_id=1,
            event_type="applied",
            details="Owner confirmed sending",
            event_date=now,
        ),
        "tailored_documents": dict(
            id=1,
            job_match_id=1,
            doc_type="cv",
            tex_path="cvs/test.tex",
            pdf_path="cvs/test.pdf",
            pdf_sha256="a" * 64,
            diff_json={"edits": 1},
            llm_prompt="Tailor this CV",
            llm_response="Updated CV",
            created_at=now,
        ),
        "search_settings": dict(
            id=1,
            keywords={"include": ["lab"]},
            excluded_keywords=["sales"],
            locations=["Example City"],
            salary_min=40000,
            experience_min=1,
            experience_max=5,
            remote_only=False,
            job_types=["permanent"],
            languages=["en"],
            excluded_companies=["Example Agency"],
            daily_limit=4,
            min_match_score=55.0,
            countries=["FR"],
            cv_modification_sensitivity="balanced",
            cv_tailoring_enabled=True,
            max_results_per_source=15,
            max_job_age_days=7,
        ),
    }
    with eng.begin() as conn:
        conn.execute(text("PRAGMA foreign_keys=ON"))
        for table, values in rows.items():
            conn.execute(metadata.tables[table].insert().values(**values))
        original = {
            table: [dict(row) for row in conn.execute(text(f"SELECT * FROM {table}")).mappings()]
            for table in rows
        }
        indexes = conn.execute(
            text(
                "SELECT name, sql FROM sqlite_master WHERE type='index' AND tbl_name='job_matches' ORDER BY name"
            )
        ).all()
        roots = conn.execute(
            text(
                "SELECT name, rootpage FROM sqlite_master WHERE name IN ('job_matches', 'search_settings') ORDER BY name"
            )
        ).all()

    new_columns = {
        "job_matches": {
            "triage",
            "triage_reason",
            "triage_quote",
            "triage_missing",
            "triage_model",
            "triaged_at",
            "criteria_hash",
            "owner_label",
            # Added later by r01_paced_search, which "head" includes.
            "pre_score",
            "enrich_tries",
            "enriched_at",
        },
        "search_settings": {"criteria"},
        "applications": {"accepted_terms"},
    }
    for revision in ("head", "a01_job_site_accounts"):
        if revision == "head":
            command.upgrade(cfg, revision)
        else:
            command.downgrade(cfg, revision)
        with eng.connect() as conn:
            for table, old_rows in original.items():
                current = [
                    dict(row) for row in conn.execute(text(f"SELECT * FROM {table}")).mappings()
                ]
                assert len(current) == len(old_rows)
                for old, new in zip(old_rows, current, strict=True):
                    assert {key: new[key] for key in old} == old
                    added = new_columns.get(table, set()) if revision == "head" else set()
                    assert set(new) - set(old) == added
                    # ``enrich_tries`` is the one added column with a default.
                    assert all(new[key] is None or (key, new[key]) == ("enrich_tries", 0)
                               for key in added)
            assert (
                conn.execute(
                    text(
                        "SELECT name, sql FROM sqlite_master WHERE type='index' AND tbl_name='job_matches' ORDER BY name"
                    )
                ).all()
                == indexes
            )
            assert (
                conn.execute(
                    text(
                        "SELECT name, rootpage FROM sqlite_master WHERE name IN ('job_matches', 'search_settings') ORDER BY name"
                    )
                ).all()
                == roots
            )
            with pytest.raises(IntegrityError, match="ck_job_matches_status"):
                conn.execute(text("UPDATE job_matches SET status='bad' WHERE id=1"))
            conn.rollback()
            with pytest.raises(IntegrityError, match="job_matches.job_id, job_matches.batch_date"):
                conn.execute(
                    text(
                        "INSERT INTO job_matches (job_id, score, status, batch_date, matched_at) "
                        "SELECT job_id, score, status, batch_date, matched_at FROM job_matches WHERE id=1"
                    )
                )
            conn.rollback()
            assert conn.execute(text("PRAGMA foreign_key_check")).all() == []
            new_tables = {
                "stored_answers",
                "answer_wordings",
                "open_questions",
                "prepare_requests",
                "form_model_settings",
                "autopilot_settings",
            }
            assert (new_tables & set(inspect(conn).get_table_names())) == (
                new_tables if revision == "head" else set()
            )
    eng.dispose()


@pytest.mark.parametrize("stop_at", ["owner_label", "criteria", "answer_wordings",
                                     "uq_prepare_requests_active_match", "form_model_settings",
                                     "accepted_terms", "auto_picked", "autopilot_settings"])
def test_n01_resumes_after_an_interrupted_upgrade(tmp_path, monkeypatch, stop_at):
    import sqlalchemy as sa

    path = tmp_path / "interrupted.db"
    cfg = _alembic_config(f"sqlite+aiosqlite:///{path}")
    command.upgrade(cfg, "a01_job_site_accounts")

    def interrupt(conn, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith(("ALTER", "CREATE")) and stop_at in statement:
            raise RuntimeError("power loss")

    sa.event.listen(sa.engine.Engine, "before_cursor_execute", interrupt)
    try:
        with pytest.raises(RuntimeError, match="power loss"):
            command.upgrade(cfg, "head")
    finally:
        sa.event.remove(sa.engine.Engine, "before_cursor_execute", interrupt)
    command.upgrade(cfg, "head")
    command.check(cfg)


def test_o01_keeps_the_queue_and_starts_with_autopilot_off(tmp_path):
    db = tmp_path / "autopilot.db"
    cfg = _alembic_config(f"sqlite+aiosqlite:///{db}")
    command.upgrade(cfg, "n01_form_model_shortlist")
    eng = create_engine(f"sqlite:///{db}")
    with eng.begin() as conn:
        for statement in (
            "INSERT INTO jobs (id, title, company, url, dedup_hash, scraped_at) "
            "VALUES (1, 'Lab engineer', 'Example', 'https://example.com', 'one', '2026-12-28')",
            "INSERT INTO job_matches (id, job_id, score, status, batch_date, matched_at) "
            "VALUES (1, 1, 80, 'new', '2026-12-28', '2026-12-28')",
            "INSERT INTO applications (id, job_match_id, method, status, created_at) "
            "VALUES (1, 1, 'assisted', 'awaiting_submission', '2026-12-28')",
            "INSERT INTO prepare_requests "
            "(id, job_match_id, application_id, apply_url, host, status) "
            "VALUES (1, 1, 1, 'https://example.com', 'example.com', 'ready')",
        ):
            conn.execute(text(statement))
    command.upgrade(cfg, "head")
    with eng.begin() as conn:
        assert conn.execute(text("SELECT status, auto_picked FROM prepare_requests")).one() == (
            "ready", 0)
        assert conn.execute(text("SELECT accepted_terms FROM applications")).scalar() is None
        conn.execute(text("INSERT INTO autopilot_settings (id) VALUES (1)"))
        assert conn.execute(text(
            "SELECT enabled, paused, accept_terms, auto_pick, send_written, site_profile, "
            "active_from, active_until FROM autopilot_settings")).one() == (
            0, 0, 0, 0, 0, 0, "08:30", "20:30")
    command.downgrade(cfg, "n01_form_model_shortlist")
    with eng.connect() as conn:
        assert conn.execute(text("SELECT status FROM prepare_requests")).scalar() == "ready"
        assert conn.execute(text("SELECT status FROM applications")).scalar() == (
            "awaiting_submission")
        assert conn.execute(text("PRAGMA foreign_key_check")).all() == []
    eng.dispose()


def test_p01_keeps_a_confirmed_autopilot_and_does_not_allow_the_site_profile(tmp_path):
    db = tmp_path / "profile.db"
    cfg = _alembic_config(f"sqlite+aiosqlite:///{db}")
    command.upgrade(cfg, "o01_autopilot")
    eng = create_engine(f"sqlite:///{db}")
    with eng.begin() as conn:
        conn.execute(text(
            "INSERT INTO autopilot_settings (id, enabled, auto_pick) VALUES (1, 1, 1)"))
    command.upgrade(cfg, "head")
    with eng.connect() as conn:
        assert conn.execute(text(
            "SELECT enabled, auto_pick, site_profile FROM autopilot_settings")).one() == (1, 1, 0)
    command.downgrade(cfg, "o01_autopilot")
    with eng.connect() as conn:
        assert conn.execute(text("SELECT enabled, auto_pick FROM autopilot_settings")).one() == (
            1, 1)
        columns = {row[1] for row in conn.execute(text("PRAGMA table_info(autopilot_settings)"))}
    assert "site_profile" not in columns
    eng.dispose()


def test_q01_removes_the_adzuna_source_and_keeps_its_jobs(tmp_path):
    db = tmp_path / "q01.db"
    cfg = _alembic_config(f"sqlite+aiosqlite:///{db}")
    command.upgrade(cfg, "p01_autopilot_site_profile")
    eng = create_engine(f"sqlite:///{db}")
    with eng.begin() as c:
        c.execute(text(
            "INSERT INTO job_sources (id, name, type, enabled, created_at, fail_count) VALUES "
            "(1, 'adzuna', 'api', 1, '2026-01-01', 0), (2, 'linkedin', 'browser', 1, '2026-01-01', 0)"
        ))
        c.execute(text(
            "INSERT INTO jobs (id, source_id, title, company, url, dedup_hash, scraped_at) VALUES "
            "(1, 1, 't', 'c', 'u1', 'h1', '2026-01-01'), (2, 2, 't', 'c', 'u2', 'h2', '2026-01-01')"
        ))
    command.upgrade(cfg, "head")
    command.downgrade(cfg, "p01_autopilot_site_profile")
    with eng.connect() as c:
        sources = c.execute(text("SELECT name FROM job_sources")).scalars().all()
        jobs = c.execute(text("SELECT id, source_id FROM jobs ORDER BY id")).all()
    eng.dispose()
    assert sources == ["linkedin"]
    assert [tuple(row) for row in jobs] == [(1, None), (2, 2)]


def test_r01_keeps_jobs_and_matches_and_can_run_twice(tmp_path):
    db = tmp_path / "r01.db"
    cfg = _alembic_config(f"sqlite+aiosqlite:///{db}")
    command.upgrade(cfg, "q01_remove_adzuna_source")
    eng = create_engine(f"sqlite:///{db}")
    with eng.begin() as c:
        c.execute(text(
            "INSERT INTO job_sources (id, name, type, enabled, created_at, fail_count) VALUES "
            "(1, 'linkedin', 'browser', 1, '2026-01-01', 0)"
        ))
        c.execute(text(
            "INSERT INTO jobs (id, source_id, title, company, url, dedup_hash, scraped_at, "
            "description) VALUES (1, 1, 't1', 'c', 'u1', 'h1', '2026-01-01', ''), "
            "(2, NULL, 't2', 'c', 'u2', 'h2', '2026-01-01', 'a long text')"
        ))
        c.execute(text(
            "INSERT INTO job_matches (id, job_id, score, status, matched_at, provisional, "
            "location_unverified, triage, criteria_hash) VALUES "
            "(1, 1, 50.0, 'new', '2026-01-02', 1, 0, 'title_only', 'alert'), "
            "(2, 2, 71.5, 'applied', '2026-01-03', 0, 0, 'apply', 'abc')"
        ))
    before = _rows(eng)
    command.upgrade(cfg, "r01_paced_search")
    with eng.connect() as c:
        added = c.execute(text(
            "SELECT id, pre_score, enrich_tries, enriched_at FROM job_matches ORDER BY id"
        )).all()
        assert [tuple(r) for r in added] == [(1, None, 0, None), (2, None, 0, None)]
        assert c.execute(text("SELECT count(*) FROM search_plan")).scalar() == 0
        assert c.execute(text("SELECT count(*) FROM host_budgets")).scalar() == 0
    assert _rows(eng) == before

    # An upgrade interrupted before the revision was recorded runs again without harm.
    with eng.begin() as c:
        c.execute(text("UPDATE alembic_version SET version_num = 'q01_remove_adzuna_source'"))
        c.execute(text(
            "INSERT INTO search_plan (source_id, keyword, location, page, pending, fail_count) "
            "VALUES (1, 'robotics', 'Paris', 1, 1, 0)"
        ))
    command.upgrade(cfg, "r01_paced_search")
    with eng.connect() as c:
        assert c.execute(text("SELECT count(*) FROM search_plan")).scalar() == 1
    assert _rows(eng) == before

    command.downgrade(cfg, "q01_remove_adzuna_source")
    assert _rows(eng) == before
    with eng.connect() as c:
        tables = {r[0] for r in c.execute(text("SELECT name FROM sqlite_master"))}
    eng.dispose()
    assert "search_plan" not in tables and "host_budgets" not in tables


def _rows(eng) -> dict:
    """The stored jobs and matches, by the columns that existed before r01."""
    with eng.connect() as c:
        return {
            "jobs": [tuple(r) for r in c.execute(text(
                "SELECT id, source_id, title, company, url, dedup_hash, description "
                "FROM jobs ORDER BY id"))],
            "matches": [tuple(r) for r in c.execute(text(
                "SELECT id, job_id, score, status, matched_at, provisional, triage, "
                "criteria_hash FROM job_matches ORDER BY id"))],
            "sources": [tuple(r) for r in c.execute(text(
                "SELECT id, name, type, enabled FROM job_sources ORDER BY id"))],
        }


def test_r05_allows_the_information_request_and_keeps_the_hosts_of_a_form(tmp_path):
    from sqlalchemy import inspect
    from sqlalchemy.exc import IntegrityError

    db = tmp_path / "r05.db"
    cfg = _alembic_config(f"sqlite+aiosqlite:///{db}")
    command.upgrade(cfg, "q01_remove_adzuna_source")
    eng = create_engine(f"sqlite:///{db}")
    mail = (
        "INSERT INTO gmail_messages (gmail_message_id, gmail_thread_id, account_email, "
        "from_address, from_domain, received_at, created_at, category) VALUES "
        "('{0}', '{0}', 'a@b.example', 'c@d.example', 'd.example', '2026-01-01', "
        "'2026-01-01', '{1}')"
    )
    with eng.begin() as c:
        c.execute(text(mail.format("m1", "ats_ack")))
    with eng.connect() as c, pytest.raises(IntegrityError, match="ck_gmail_messages_category"):
        c.execute(text(mail.format("m2", "info_request")))
    command.upgrade(cfg, "head")
    with eng.begin() as c:
        c.execute(text(mail.format("m2", "info_request")))
        assert "reached_hosts" in {col["name"] for col in inspect(c).get_columns("prepare_requests")}
    with eng.connect() as c, pytest.raises(IntegrityError, match="ck_gmail_messages_category"):
        c.execute(text(mail.format("m3", "invented")))
    command.downgrade(cfg, "q01_remove_adzuna_source")
    with eng.connect() as c:
        kept = c.execute(text(
            "SELECT gmail_message_id, category FROM gmail_messages ORDER BY 1")).all()
        columns = {col["name"] for col in inspect(c).get_columns("prepare_requests")}
    eng.dispose()
    assert [tuple(row) for row in kept] == [("m1", "ats_ack"), ("m2", "unknown")]
    assert "reached_hosts" not in columns


def test_r08_starts_every_site_at_the_pace_of_before_and_can_run_twice(tmp_path):
    from sqlalchemy import inspect

    db = tmp_path / "r08.db"
    cfg = _alembic_config(f"sqlite+aiosqlite:///{db}")
    command.upgrade(cfg, "r07_form_trace_and_voice")
    eng = create_engine(f"sqlite:///{db}")
    budget = (
        "SELECT host, revision, day_count, day_enriched, block_seconds, block_count, "
        "block_kind, last_note FROM host_budgets ORDER BY host"
    )
    with eng.begin() as c:
        c.execute(text(
            "INSERT INTO host_budgets (host, revision, day_count, day_enriched, block_seconds, "
            "block_count, block_kind, last_note) VALUES "
            "('linkedin.com', 7, 12, 3, 7201, 1, 'enrich', 'HTTP 429'), "
            "('indeed.com', 1, 1, 0, 0, 0, NULL, 'HTTP 200')"
        ))
        before = [tuple(r) for r in c.execute(text(budget))]
    command.upgrade(cfg, "r08_adaptive_gap")
    with eng.connect() as c:
        factors = c.execute(text("SELECT host, gap_factor FROM host_budgets ORDER BY host")).all()
        assert [tuple(r) for r in factors] == [("indeed.com", 1.0), ("linkedin.com", 1.0)]
        assert [tuple(r) for r in c.execute(text(budget))] == before

    # An upgrade interrupted before the revision was recorded runs again without harm, and
    # keeps a factor that was stored meanwhile.
    with eng.begin() as c:
        c.execute(text("UPDATE alembic_version SET version_num = 'r07_form_trace_and_voice'"))
        c.execute(text("UPDATE host_budgets SET gap_factor = 2.5 WHERE host = 'linkedin.com'"))
    command.upgrade(cfg, "r08_adaptive_gap")
    with eng.connect() as c:
        assert c.execute(text(
            "SELECT gap_factor FROM host_budgets WHERE host = 'linkedin.com'")).scalar() == 2.5
        # A row written without the column gets the pace of before.
        c.execute(text("INSERT INTO host_budgets (host) VALUES ('glassdoor.com')"))
        assert c.execute(text(
            "SELECT gap_factor FROM host_budgets WHERE host = 'glassdoor.com'")).scalar() == 1.0

    command.downgrade(cfg, "r07_form_trace_and_voice")
    with eng.connect() as c:
        columns = {col["name"] for col in inspect(c).get_columns("host_budgets")}
        kept = [tuple(r) for r in c.execute(text(budget))]
    eng.dispose()
    assert "gap_factor" not in columns and kept == before


def test_x02_drops_the_bracket_after_the_city_and_keeps_every_job(tmp_path):
    db = tmp_path / "x02.db"
    cfg = _alembic_config(f"sqlite+aiosqlite:///{db}")
    command.upgrade(cfg, "x01_automation_stage")
    eng = create_engine(f"sqlite:///{db}")
    old = {1: ("Lyon (On-site)", "old-1"), 2: ("Lyon", dedup_key("Acme", "Dev", "Lyon")),
           3: ("Paris (Hybrid)", "old-3"), 4: ("Nantes", "kept")}
    with eng.begin() as c:
        for i, (location, key) in old.items():
            c.execute(text(
                "INSERT INTO jobs (id, title, company, location, url, dedup_hash, scraped_at)"
                " VALUES (:i, 'Dev', 'Acme', :l, :u, :h, '2026-12-01')"),
                {"i": i, "l": location, "u": f"https://jobs.test/{i}", "h": key})
    command.upgrade(cfg, "x02_city_without_brackets")
    with eng.connect() as c:
        keys = {row[0]: row[1] for row in c.execute(text("SELECT id, dedup_hash FROM jobs"))}
    eng.dispose()
    # Job 1 is the same opening as job 2. Both rows stay, and the next find is job 2.
    assert keys == {1: "old-1", 2: old[2][1], 3: dedup_key("Acme", "Dev", "Paris"), 4: "kept"}
