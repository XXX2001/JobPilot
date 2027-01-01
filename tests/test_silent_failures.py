"""T3 — Silent-failure elimination regression tests.

One test per deliverable in `.claude/plans/jolly-squishing-babbage.md`
section "T3 — Silent-failure elimination". Each test should fail on
``main`` before the T3 fix and pass after.
"""
from __future__ import annotations

import asyncio
import logging
from unittest.mock import MagicMock

import pytest

# ---------------------------------------------------------------------------
# Deliverable 1 — Tectonic timeout
# ---------------------------------------------------------------------------


class _FakeProc:
    """An async process stand-in whose ``communicate()`` never returns.

    Mimics the ``asyncio`` Process API used by ``LaTeXCompiler``.
    """

    def __init__(self) -> None:
        self.returncode: int | None = None
        self.killed = False

    async def communicate(self):
        # Wait forever — the compiler's wait_for() must time out and kill us.
        await asyncio.Event().wait()
        return (b"", b"")

    def kill(self) -> None:
        self.killed = True
        self.returncode = -9

    async def wait(self) -> int:
        return self.returncode if self.returncode is not None else 0


@pytest.mark.asyncio
async def test_tectonic_timeout_raises_latex_compile_timeout(tmp_path, monkeypatch):
    """A hung tectonic call must raise ``LaTeXCompileTimeout`` after the
    configured budget, not block the worker forever."""
    from backend.config import settings
    from backend.latex.compiler import LaTeXCompiler, LaTeXCompileTimeout

    # Speed up the test — 0.1 s budget instead of 60.
    monkeypatch.setattr(settings, "TECTONIC_TIMEOUT_SECONDS", 0.1)

    compiler = LaTeXCompiler()
    # Pretend tectonic is on the PATH so we get past the existence check.
    monkeypatch.setattr(compiler, "_find_tectonic", lambda: "/usr/bin/false")

    fake = _FakeProc()

    async def fake_create(*args, **kwargs):
        return fake

    monkeypatch.setattr(
        "backend.latex.compiler.asyncio.create_subprocess_exec",
        fake_create,
    )

    tex_path = tmp_path / "cv.tex"
    tex_path.write_text("\\documentclass{article}\\begin{document}hi\\end{document}")

    with pytest.raises(LaTeXCompileTimeout):
        await compiler.compile(tex_path, output_dir=tmp_path)
    assert fake.killed, "compiler must kill the hung process on timeout"


# ---------------------------------------------------------------------------
# Deliverable 2 — LLM call timeout (wired through to the SDK transport)
# ---------------------------------------------------------------------------


def test_llm_client_installs_timeout(monkeypatch):
    """The provider adapter must hand a per-request timeout to the SDK client."""
    monkeypatch.setattr("backend.config.settings.LLM_TIMEOUT_SECONDS", 45.0)

    captured: dict = {}

    def fake_async_openai(**kw):
        captured.update(kw)
        return MagicMock()

    monkeypatch.setattr(
        "backend.llm.providers.openai_compat.AsyncOpenAI", fake_async_openai
    )

    from backend.llm.providers.openai_compat import OpenAICompatClient

    OpenAICompatClient()
    assert captured.get("timeout") == 45.0, "adapter must pass timeout to AsyncOpenAI"


# ---------------------------------------------------------------------------
# Deliverable 4 — Form-filler logs WARN on fill failure (not DEBUG)
# ---------------------------------------------------------------------------


def test_form_filler_logs_warning_on_fill_failure():
    """The fill-exception catch in PlaywrightFormFiller must surface at
    WARNING with selector/field name in the message — never DEBUG."""
    import inspect

    from backend.applier import form_filler

    src = inspect.getsource(form_filler)
    # Previous bug: silent .debug for each of the three swallow points.
    assert 'logger.debug("Could not fill' not in src
    assert 'logger.debug("CV upload failed' not in src
    assert 'logger.debug("Letter upload failed' not in src
    # New shape must be present (one of the WARNING messages).
    assert "Form fill failed: selector=" in src
    assert "CV upload failed: selector=" in src
    assert "Letter upload failed: selector=" in src


# ---------------------------------------------------------------------------
# Deliverable 7 — OAuth callback error redirect
# ---------------------------------------------------------------------------


def test_oauth_callback_bad_state_redirects_with_gmail_error(monkeypatch):
    """Bad state must redirect to /settings?gmail_error=invalid_state, not
    return a bare 400 JSON the SPA cannot handle."""
    from starlette.testclient import TestClient

    monkeypatch.setenv("GMAIL_CLIENT_ID", "test-client.apps.googleusercontent.com")
    monkeypatch.setenv("GMAIL_CLIENT_SECRET", "test-secret")
    import backend.config as cfg

    # monkeypatch (not bare assignment) so the global settings object is
    # restored at teardown and does not pollute later tests.
    monkeypatch.setattr(cfg, "settings", cfg._load_settings())
    from backend.main import app

    with TestClient(app, raise_server_exceptions=False) as client:
        resp = client.get(
            "/api/gmail/oauth/callback?code=x&state=forged",
            follow_redirects=False,
        )
    assert resp.status_code == 302
    assert resp.headers["location"] == "/settings?gmail_error=invalid_state"


# ---------------------------------------------------------------------------
# Deliverable 8 — _clean_html selector-failure alarm
# ---------------------------------------------------------------------------


def test_a_content_selector_without_a_match_warns_and_reads_the_whole_page(caplog):
    from backend.scraping.scrapling_fetcher import page_text

    with caplog.at_level(logging.WARNING, logger="backend.scraping.scrapling_fetcher"):
        assert "no jobs here" in page_text("<html><body><p>no jobs here</p></body></html>",
                                           "google_jobs")
    assert "google_jobs: no content selector matches" in caplog.text


# ---------------------------------------------------------------------------
# Deliverable 10 — apply_review survives no-client (engine cache + API)
# ---------------------------------------------------------------------------


def test_engine_records_and_returns_pending_review():
    """The engine must accept a record_pending_review call and return the
    same payload from get_pending_review."""
    from backend.applier.engine import ApplicationEngine

    engine = ApplicationEngine()
    engine.record_pending_review(
        42, filled_fields={"#name": "Alice"}, screenshot_b64="abc"
    )
    out = engine.get_pending_review(42)
    assert out is not None
    assert out["job_id"] == 42
    assert out["filled_fields"] == {"#name": "Alice"}
    assert out["screenshot_b64"] == "abc"


def test_engine_clears_pending_review_on_signal_confirm():
    """A confirm signal consumes the snapshot — second GET should 404."""
    from backend.applier.engine import ApplicationEngine

    engine = ApplicationEngine()
    engine.record_pending_review(7, filled_fields={}, screenshot_b64=None)
    # signal_confirm sets the confirm_event when present; register it so the
    # method finds something to set.
    engine._confirm_events[7] = asyncio.Event()
    engine.signal_confirm(7)
    assert engine.get_pending_review(7) is None


def test_review_state_endpoint_returns_cached_payload(test_app):
    """GET /api/applications/{id}/review-state returns the cached snapshot."""
    from backend.main import app

    engine = getattr(app.state, "apply_engine", None)
    if engine is None:
        pytest.skip("apply_engine not initialised in test app")

    engine.record_pending_review(
        99, filled_fields={"#email": "a@b.com"}, screenshot_b64="png-bytes"
    )
    try:
        resp = test_app.get("/api/applications/99/review-state")
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["job_id"] == 99
        assert body["filled_fields"] == {"#email": "a@b.com"}
        assert body["screenshot_b64"] == "png-bytes"
    finally:
        engine._pending_reviews.pop(99, None)


def test_review_state_endpoint_404_when_no_pending(test_app):
    from backend.main import app

    engine = getattr(app.state, "apply_engine", None)
    if engine is None:
        pytest.skip("apply_engine not initialised in test app")
    engine._pending_reviews.pop(123456, None)
    resp = test_app.get("/api/applications/123456/review-state")
    assert resp.status_code == 404
