"""Pytest configuration for JobPilot.

Test-DB isolation strategy (T8):

* **One SQLite file per pytest *worker***. With ``pytest-xdist -n auto`` each
  worker process gets its own ``JOBPILOT_DATA_DIR`` under ``tempfile.mkdtemp``.
  Single-process runs get one anyway. This is selected purely by
  ``PYTEST_XDIST_WORKER`` so the layout is symmetric.
* **A function-scoped autouse fixture wipes every table between tests.** This
  keeps the test set order-independent and removes the need for the email-
  prefix workaround (``creds-``/``auth-u1``/``sync-u1``/…) that earlier Gmail
  tests had to use to dodge the unique constraint on
  ``gmail_credentials.email_address``.
* **The data-dir env var is set BEFORE any backend import.** ``backend.database``
  creates its engine at import time using ``settings.jobpilot_data_dir``;
  setting the env var here is the only way to redirect it.

This file deliberately keeps ``init_db()`` as the table-creation hook (so the
Alembic ``upgrade head`` path is exercised against every test DB), rather than
running raw ``Base.metadata.create_all``.
"""

from __future__ import annotations

import asyncio
import atexit
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

import pytest

# ── sys.path ───────────────────────────────────────────────────────────────
# Ensure project root is in sys.path so tests can import ``backend``.
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


# ── Per-worker JOBPILOT_DATA_DIR ───────────────────────────────────────────
# pytest-xdist sets PYTEST_XDIST_WORKER to ``gw0``/``gw1``/… in each worker
# process. We append it to the tmp dir name so workers never share a SQLite
# file. In a single-process run the var is unset and we fall back to ``main``.
_WORKER_ID = os.environ.get("PYTEST_XDIST_WORKER", "main")
_TEST_DATA_DIR = tempfile.mkdtemp(prefix=f"jobpilot-test-{_WORKER_ID}-")
os.environ["JOBPILOT_DATA_DIR"] = _TEST_DATA_DIR
# The developer's .env may switch the monitor on: tests never poll or push for real.
os.environ["MONITOR_ENABLED"] = "false"
os.environ["NTFY_URL"] = ""
os.environ["FORM_MODEL_API_KEY"] = ""
os.environ["LINKEDIN_READER_ENABLED"] = "false"
os.environ["SIGNED_IN_SITES"] = ""
os.environ["CAPTCHA_MODEL_URL"] = ""
os.environ["CHROME_SEARCH_SITES"] = ""
os.environ["INPUT_PACE"] = "0"
# Tests that need the pace of board requests set it themselves.
os.environ["BOARD_GAP_SECONDS"] = "0,0"
os.environ["CHROME_READ_GAP_SECONDS"] = "0,0"
os.environ["SEARCH_REPEAT_HOURS"] = "0"
os.environ["SEARCH_TICK_SECONDS"] = "86400"
os.environ["FORM_WORK_SECONDS"] = "900"
os.environ["FORM_MODEL_CALLS"] = "90"
os.environ["WAITING_TABS_MAX"] = "3"
os.environ["AUTOPILOT_TABS_MAX"] = "6"
os.environ["JOBPILOT_AUTOPILOT"] = "false"
os.environ["JOBPILOT_AUTO_SUBMIT_ENABLED"] = "false"
os.environ["SAME_HOST_GAP_SECONDS"] = "480,720"
os.environ["OTHER_HOST_GAP_SECONDS"] = "90"
os.environ["SHORTLIST_TICK_SECONDS"] = "86400"
os.environ["PREPARE_TICK_SECONDS"] = "86400"

# Seed dummy credentials so backend.config.Settings() doesn't refuse to load
# on fresh checkouts / CI machines that don't have a real ``.env``.
os.environ.setdefault("JOBPILOT_ALLOWED_HOSTS", "testserver")  # TestClient Host header (W07)
os.environ.setdefault("LLM_API_KEY", "test-key-not-real")
os.environ.setdefault("BROWSER_LLM_API_KEY", "test-key-not-real")

atexit.register(lambda: shutil.rmtree(_TEST_DATA_DIR, ignore_errors=True))


# ── Shards (CI only, see tests/shards.py) ──────────────────────────────────


def pytest_collection_modifyitems(config, items):
    if shard := os.environ.get("JOBPILOT_TEST_SHARD"):
        from tests.shards import in_shard

        others = [item for item in items if not in_shard(item.nodeid, shard)]
        items[:] = [item for item in items if in_shard(item.nodeid, shard)]
        config.hook.pytest_deselected(items=others)


# ── Time limit (tools/check.sh only) ───────────────────────────────────────


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_setup(item):
    """After ``JOBPILOT_TEST_DEADLINE`` (Unix time), the quick check starts no more tests."""
    deadline = os.environ.get("JOBPILOT_TEST_DEADLINE")
    if deadline and time.time() > float(deadline):
        pytest.skip("out of time, left to CI")


# ── Schema bootstrap (once per worker) ─────────────────────────────────────
# ``init_db()`` is idempotent but does a small amount of I/O each call. Run
# it exactly once per worker via a session-scoped fixture; per-test wiping
# below keeps the tables empty after that.


def _run_init_db_sync() -> None:
    """Import ``backend.database.init_db`` lazily and run it on a fresh loop."""
    from backend.database import init_db

    asyncio.run(init_db())


@pytest.fixture(scope="session", autouse=True)
def _bootstrap_test_db():
    """Create tables once per worker, before any test runs."""
    _run_init_db_sync()
    yield


# ── Per-test wipe ──────────────────────────────────────────────────────────
# Between tests, DELETE FROM every table in dependency-safe order. This is
# significantly faster than ``drop_all`` + ``create_all`` and equivalent for
# isolation purposes since we don't depend on auto-incremented IDs being
# reset between tests (those IDs are still unique within a test).
#
# Order matters for the (few) FK relationships we declare with
# ondelete=CASCADE — children first, parents last — so an explicit list is
# more reliable than walking ``Base.metadata.sorted_tables`` in reverse.
_WIPE_ORDER: tuple[str, ...] = (
    "answer_wordings",
    "stored_answers",
    "open_questions",
    "prepare_requests",
    "form_model_settings",
    "autopilot_settings",
    "application_correspondence",
    "application_events",
    "applications",
    "tailored_documents",
    "search_plan",
    "host_budgets",
    "job_matches",
    "jobs",
    "job_sources",
    "gmail_messages",
    "gmail_credentials",
    "site_credentials",
    "browser_sessions",
    "search_settings",
    "user_profile",
)


async def _wipe_all_tables() -> None:
    """DELETE FROM every known table. Idempotent."""
    from sqlalchemy import text

    from backend.database import engine

    async with engine.begin() as conn:
        # Defer FK checks until COMMIT so the wipe order isn't load-bearing
        # for the declared FK constraints. ``defer_foreign_keys`` is scoped to
        # the current transaction and auto-resets at COMMIT, so the persistent
        # ``foreign_keys=ON`` set by the connect listener survives — unlike
        # toggling ``foreign_keys=OFF``, which would leave pooled connections
        # with enforcement disabled for the rest of the session.
        await conn.execute(text("PRAGMA defer_foreign_keys = ON"))
        for table in _WIPE_ORDER:
            await conn.execute(text(f"DELETE FROM {table}"))


@pytest.fixture(autouse=True)
def _reset_db_between_tests():
    """Wipe tables before each test for full isolation.

    Wiping BEFORE the test (rather than after) is a deliberate choice:
    if a test fails, its rows remain visible for post-mortem debugging
    via ``sqlite3`` against ``$JOBPILOT_DATA_DIR/jobpilot.db``.
    """
    asyncio.run(_wipe_all_tables())
    Path(_TEST_DATA_DIR, "choices.json").unlink(missing_ok=True)
    yield


@pytest.fixture(autouse=True)
def _short_wait_for_a_confirmation(monkeypatch):
    """After a send, the page is read again for 20 s; a test page answers at once or never."""
    from backend.applier.harness import runner

    monkeypatch.setattr(runner, "CONFIRMATION_WAIT_S", 0.2)
    monkeypatch.setattr(runner, "_CONFIRMATION_LOOK_S", 0.1)


@pytest.fixture(autouse=True)
def _no_wait_between_requests_to_a_public_interface(monkeypatch):
    from backend.scraping import budget

    monkeypatch.setattr(budget, "PUBLIC_GAP_S", (0.0, 0.0))


@pytest.fixture(autouse=True)
def _no_model_writes_a_map(monkeypatch):
    """A page that no map reads is shown to the owner's model: not in a test."""
    from backend.scraping import site_map

    async def refuse(_prompt, _schema):
        raise RuntimeError("Tests ask no model")

    monkeypatch.setattr(site_map, "ask_model", refuse)
    monkeypatch.setattr(site_map, "_pause_until", {})


@pytest.fixture(autouse=True)
def _no_chrome_for_runs(monkeypatch):
    """An apply run starts the JobPilot Chrome: never on the desktop of whoever runs tests."""
    from backend.browser import chrome

    def refuse():
        raise RuntimeError("Tests start no JobPilot Chrome")

    monkeypatch.setattr(chrome, "_start_for_run", refuse)


@pytest.fixture(autouse=True)
def _no_request_to_a_job_site(monkeypatch):
    """Board pages come from fixtures and from the local server of ``tests/boards_server.py``:
    a test never sends a request to a real job site."""
    from urllib.parse import urlsplit

    from scrapling.fetchers import Fetcher

    real = Fetcher.get

    def local_only(url, **kwargs):
        if urlsplit(url).hostname != "127.0.0.1":
            raise RuntimeError("Tests send no request to a job site")
        return real(url, **kwargs)

    monkeypatch.setattr(Fetcher, "get", local_only)


# ── App + settings fixtures (unchanged from pre-T8) ────────────────────────


@pytest.fixture
def test_app():
    """Provide a TestClient for the FastAPI app."""
    if os.getcwd() not in sys.path:
        sys.path.insert(0, os.getcwd())

    from starlette.testclient import TestClient

    from backend.main import app

    with TestClient(app, raise_server_exceptions=False) as client:
        client.get("/api/session")  # W07: authenticated local session for commands
        yield client


@pytest.fixture
def test_settings(monkeypatch):
    """Return a Settings instance with deterministic test values."""
    if os.getcwd() not in sys.path:
        sys.path.insert(0, os.getcwd())

    monkeypatch.setenv("LLM_API_KEY", "test-key-not-real")
    monkeypatch.setenv("BROWSER_LLM_API_KEY", "test-key-not-real")
    monkeypatch.setenv("JOBPILOT_HOST", "127.0.0.1")
    monkeypatch.setenv("JOBPILOT_PORT", "8000")

    from backend.config import Settings

    return Settings()
