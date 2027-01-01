"""An error that no route expected."""

from __future__ import annotations

# ─── Global exception handler ────────────────────────────────────────────────


def test_global_exception_handler_returns_json():
    """Unhandled exceptions return JSON {error, code} instead of raw 500 HTML."""
    from fastapi import FastAPI
    from starlette.testclient import TestClient

    # Build a minimal app and attach the same exception handler used by main.py
    from backend.main import app as main_app

    mini_app = FastAPI()

    # Copy the exception handler from the main app
    generic_handler = main_app.exception_handlers.get(Exception)
    if generic_handler is not None:
        mini_app.add_exception_handler(Exception, generic_handler)

    @mini_app.get("/api/explode")
    async def explode():
        raise RuntimeError("intentional test explosion")

    with TestClient(mini_app, raise_server_exceptions=False) as c:
        resp = c.get("/api/explode")

    assert resp.status_code == 500
    data = resp.json()
    assert data.get("code") == "internal_error"
    assert "error" in data
    # Must NOT expose internal details
    assert "intentional test explosion" not in data.get("error", "")
