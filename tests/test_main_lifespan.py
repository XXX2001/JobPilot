"""A start that fails stops: half an app would only fail later, at the first form."""

from __future__ import annotations

import pytest
from starlette.testclient import TestClient


def test_a_client_that_cannot_be_made_stops_the_start(monkeypatch: pytest.MonkeyPatch) -> None:
    from backend.llm import factory as factory_module

    def _boom() -> object:
        raise RuntimeError("simulated LLM client construction failure")

    monkeypatch.setattr(factory_module, "make_llm_client", _boom)

    from backend.main import app

    with pytest.raises(RuntimeError, match="simulated LLM client construction failure"):
        with TestClient(app):
            pass  # pragma: no cover — we expect startup to fail before yield


def test_a_failed_migration_stops_the_start(monkeypatch: pytest.MonkeyPatch) -> None:
    """W02 / F20 — a failed schema migration must abort startup, not log and continue."""
    from backend import database

    async def _boom() -> None:
        raise RuntimeError("simulated alembic upgrade failure")

    monkeypatch.setattr(database, "init_db", _boom)

    from backend.main import app

    with pytest.raises(RuntimeError, match="simulated alembic upgrade failure"):
        with TestClient(app):
            pass  # pragma: no cover


@pytest.mark.parametrize("enabled", [False, True])
def test_lifespan_registers_monitor_tick_only_when_enabled(
    monkeypatch: pytest.MonkeyPatch, enabled: bool
) -> None:
    """The monitor polls nothing unless the owner turned it on (MONITOR_ENABLED)."""
    from backend.config import Settings, settings
    from backend.main import app

    assert Settings.model_fields["MONITOR_ENABLED"].default is False
    # Set both ways explicitly: a developer's .env must not decide this test.
    monkeypatch.setattr(settings, "MONITOR_ENABLED", enabled)
    monkeypatch.setattr(settings, "MONITOR_TICK_SECONDS", 45)

    with TestClient(app) as client:
        scheduler = client.app.state.scheduler  # type: ignore[attr-defined]
        job = scheduler.get_job("monitor_tick")
        assert scheduler.get_job("gmail_poll") is not None
        if not enabled:
            assert job is None
            return
        assert job is not None
        assert job.trigger.interval.total_seconds() == 45
        assert job.max_instances == 1 and job.coalesce is True
