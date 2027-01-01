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
