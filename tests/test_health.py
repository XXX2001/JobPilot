"""GET /api/health asks the database, and its answer tells no internals."""

from __future__ import annotations

import tomllib
from datetime import UTC, datetime
from pathlib import Path

import pytest

from backend import database

PROJECT = Path(__file__).resolve().parents[1] / "pyproject.toml"


@pytest.mark.parametrize("found", [None, "/usr/bin/tectonic"])
def test_health_of_an_app_that_works(test_app, monkeypatch, found):
    monkeypatch.setattr("shutil.which", lambda *_, **__: found)
    answer = test_app.get("/api/health")
    shown = answer.json()
    assert answer.status_code == 200
    assert (shown["status"], shown["db"], shown["db_error_code"]) == ("ok", "ok", None)
    version = tomllib.loads(PROJECT.read_text(encoding="utf-8"))["project"]["version"]
    assert shown["version"] == version and shown["llm_key_set"] is True
    assert abs((datetime.now(UTC) - datetime.fromisoformat(shown["timestamp"])).seconds) < 60
    if found:
        assert shown["tectonic"] and shown["tectonic_hint"] is None


def test_a_database_that_does_not_work_is_503_without_its_error(test_app, monkeypatch):
    def refuse():
        raise RuntimeError("connection refused on /tmp/xyz")

    monkeypatch.setattr(database, "AsyncSessionLocal", refuse)
    answer = test_app.get("/api/health")
    shown = answer.json()
    assert answer.status_code == 503 and "/tmp/xyz" not in answer.text
    assert (shown["status"], shown["db"], shown["db_error_code"]) == (
        "degraded", "error", "db_unreachable")
