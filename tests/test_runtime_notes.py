"""Faults of the runtime, configuration and API notes: each test failed before its fix."""

from __future__ import annotations

import logging
import os
import socket
import stat
import subprocess
import sys
from pathlib import Path

import httpx
import pytest
from dotenv import dotenv_values
from sqlalchemy import select
from starlette.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]


def _python(code: str, cwd: Path = ROOT, **env: str) -> subprocess.CompletedProcess[str]:
    base = {**os.environ, "PYTHONPATH": str(ROOT), "CREDENTIAL_KEY": "k" * 43 + "=", **env}
    return subprocess.run(
        [sys.executable, "-c", code], cwd=cwd, env=base, capture_output=True, text=True
    )


def test_a_broken_router_stops_the_startup():
    result = _python(
        "import sys; sys.modules['backend.api.analytics'] = None; import backend.main"
    )
    assert result.returncode != 0
    assert "backend.api.analytics" in result.stderr


def test_a_refusal_of_the_boundary_carries_cors_headers(test_app: TestClient):
    test_app.cookies.clear()
    origin = "http://localhost:5173"
    resp = test_app.post("/api/applications", json={}, headers={"Origin": origin})
    assert resp.status_code == 401
    assert resp.headers["access-control-allow-origin"] == origin


def test_a_cross_site_read_of_today_does_not_move_the_last_visit(test_app: TestClient):
    from backend import database
    from backend.models.user import UserProfile

    async def seen():
        async with database.AsyncSessionLocal() as db:
            return (await db.execute(select(UserProfile.last_dashboard_seen_at))).scalar_one()

    async def add():
        async with database.AsyncSessionLocal() as db:
            db.add(UserProfile(id=1, full_name="Test", email="test@example.com"))
            await db.commit()

    test_app.portal.call(add)
    assert test_app.get("/api/today", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 200
    assert test_app.portal.call(seen) is None
    test_app.get("/api/today", headers={"Sec-Fetch-Site": "same-origin"})
    assert test_app.portal.call(seen) is not None


def test_a_relative_data_dir_means_the_same_folder_from_any_folder(tmp_path: Path):
    result = _python(
        "from backend.config import DATA_DIR, settings; "
        "assert settings.jobpilot_data_dir == str(DATA_DIR), settings.jobpilot_data_dir",
        cwd=tmp_path,
        JOBPILOT_DATA_DIR="./somewhere",
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("text", [
    "# CREDENTIAL_KEY= is made at the first start\n",
    "  CREDENTIAL_KEY=\n",
    "OTHER=1\n",
])
def test_the_generated_key_is_saved_and_then_reused(tmp_path: Path, text: str):
    from backend.config import _stored_or_new_credential_key

    env = tmp_path / "env-file"
    env.write_text(text)
    key = _stored_or_new_credential_key(env)
    assert dotenv_values(env)["CREDENTIAL_KEY"] == key
    assert stat.S_IMODE(env.stat().st_mode) == 0o600
    assert _stored_or_new_credential_key(env) == key


@pytest.mark.parametrize("url", [
    "http://localhost/jobs", "http://LocalHost.:8000/x", "http://app.localhost/x",
])
def test_links_to_localhost_are_refused(url: str):
    from backend.security.sanitizer import sanitize_url

    assert sanitize_url(url) == ""


async def test_a_failed_push_does_not_log_the_topic(monkeypatch, caplog):
    from backend.monitor import notify

    async def post(self, url, **kwargs):
        return httpx.Response(404, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    with caplog.at_level(logging.WARNING, logger="backend.monitor.notify"):
        assert await notify._send_ntfy("https://ntfy.invalid/secret-topic", "x", {}) is False
    assert "HTTPStatusError 404" in caplog.text
    assert "secret-topic" not in caplog.text


def test_chrome_is_found_in_the_macos_application_folder(monkeypatch):
    from backend.browser import chrome

    monkeypatch.setattr(chrome.shutil, "which", lambda name: None)
    monkeypatch.setattr(chrome.os, "access", lambda p, mode: str(p).startswith("/Applications"))
    assert chrome.find_chrome() == "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"


def test_the_legacy_launcher_never_kills_what_holds_the_port(monkeypatch):
    import start

    killed: list[int] = []
    monkeypatch.setattr(os, "kill", lambda pid, sig: killed.append(pid))
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen()
        with pytest.raises(SystemExit):
            start.check_port(server.getsockname()[1])
    assert killed == []


def test_the_legacy_launcher_starts_without_a_data_folder(monkeypatch, tmp_path: Path):
    import start

    (tmp_path / "frontend" / "build").mkdir(parents=True)
    monkeypatch.setattr(start, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(start, "_find_binary", lambda name: True)
    start.check_prerequisites()


def test_an_env_file_line_with_only_a_comment_is_empty(monkeypatch, tmp_path: Path):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    import backup_db

    (tmp_path / ".env").write_text("JOBPILOT_DATA_DIR= # not set\n")
    monkeypatch.setattr(backup_db, "REPO_ROOT", tmp_path)
    assert backup_db._env_file_value("JOBPILOT_DATA_DIR") == ""


def test_backup_reads_the_data_folder_from_the_env_file(tmp_path: Path):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    for name in ("backup_db.py", "migrate_legacy_applied.py"):
        (scripts / name).write_text((ROOT / "scripts" / name).read_text())
    (tmp_path / ".env").write_text('JOBPILOT_DATA_DIR="mine"  # moved\n')
    (tmp_path / "mine").mkdir()
    import sqlite3

    with sqlite3.connect(tmp_path / "mine" / "jobpilot.db") as db:
        db.execute("CREATE TABLE applications (status TEXT)")
    env = {k: v for k, v in os.environ.items() if k != "JOBPILOT_DATA_DIR"}
    for name in ("backup_db.py", "migrate_legacy_applied.py"):
        result = subprocess.run(
            [sys.executable, str(scripts / name)], env=env, capture_output=True, text=True
        )
        assert result.returncode == 0, result.stderr
    backup = next((tmp_path / "mine" / "backups").iterdir())
    assert stat.S_IMODE(backup.stat().st_mode) & 0o077 == 0


def test_one_broken_periodic_job_leaves_the_others_and_is_named(monkeypatch):
    from backend import main
    from backend.config import settings

    warnings: list[tuple] = []
    monkeypatch.setattr(main.logger, "warning", lambda *args, **kwargs: warnings.append(args))
    monkeypatch.setattr(settings, "MONITOR_ENABLED", True)
    monkeypatch.setattr(settings, "MONITOR_TICK_SECONDS", "broken")
    with TestClient(main.app) as client:
        ids = {job.id for job in client.app.state.scheduler.get_jobs()}  # type: ignore[attr-defined]
    assert {"gmail_poll", "shortlist_tick", "prepare_tick"} <= ids
    assert "monitor_tick" not in ids
    assert any("monitor_tick" in args for args in warnings)
