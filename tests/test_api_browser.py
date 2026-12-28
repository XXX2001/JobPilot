"""/api/browser: the dedicated Chrome is started on request and never on a status read."""

from __future__ import annotations

import pytest
from starlette.testclient import TestClient

from backend.api import browser
from backend.config import settings


def test_status_never_starts_chrome(test_app: TestClient, monkeypatch):
    monkeypatch.setattr(browser, "running_endpoint", lambda: None)
    monkeypatch.setattr(browser, "ensure_chrome_running", lambda *_: 1 / 0)
    assert test_app.get("/api/browser/status").json() == {
        "running": False, "logged_in": {}, "sessions": {}}


def test_open_starts_chrome_and_shows_missing_logins(test_app: TestClient, monkeypatch):
    monkeypatch.setitem(settings.__dict__, "SIGNED_IN_SITES", ("linkedin",))
    opened: list[str] = []

    found = {"google": "signed_in", "linkedin": "signed_out", "indeed": "unknown",
             "wttj": "unknown"}

    async def sessions(port: int) -> dict[str, str]:
        return found

    monkeypatch.setattr(browser, "ensure_chrome_running", lambda data_dir: {"port": 9})
    monkeypatch.setattr(browser, "_sessions", sessions)
    monkeypatch.setattr(browser, "_open_tab", lambda port, url: opened.append(url))
    resp = test_app.post("/api/browser/open")
    assert resp.status_code == 200, resp.text
    assert resp.json() == {
        "running": True, "logged_in": {"linkedin": False, "google": True}, "sessions": found}
    assert opened == [browser.LOGIN_PAGES["linkedin"]]

    found["linkedin"] = "signed_in"
    test_app.post("/api/browser/open")
    assert len(opened) == 1  # nothing reopened once logged in


def test_show_app_opens_this_apps_page(test_app: TestClient, monkeypatch):
    seen: list[str] = []
    monkeypatch.setattr(browser, "show_app", lambda url: seen.append(url) or True)
    assert test_app.post("/api/browser/show-app").status_code == 200
    assert seen == ["http://testserver"]
    monkeypatch.setattr(browser, "show_app", lambda url: False)
    assert test_app.post("/api/browser/show-app").status_code == 503


def test_mailbox_of_forms_names_the_address_and_asks_gmail_once(test_app: TestClient, monkeypatch):
    asked = []

    async def mailbox(port, email):
        asked.append(email)
        return "other"

    browser._mailbox_seen.clear()
    monkeypatch.setattr(browser, "_mailbox", mailbox)
    monkeypatch.setattr(browser, "running_endpoint", lambda: {"port": 1})
    assert test_app.get("/api/browser/mailbox").json() == {"state": "unknown", "email": None}
    profile = {"full_name": "Mira", "email": "mira@example.test"}
    assert test_app.put("/api/settings/profile", json=profile).status_code == 200
    expected = {"state": "other", "email": "mira@example.test"}
    assert test_app.get("/api/browser/mailbox").json() == expected
    assert test_app.get("/api/browser/mailbox").json() == expected
    assert asked == ["mira@example.test"]


@pytest.mark.parametrize("outcome,state", [(0, "same"), (None, "unknown"), ("other", "other")])
async def test_mailbox_state_follows_the_mailbox_reader(monkeypatch, caplog, outcome, state):
    from unittest.mock import AsyncMock

    from backend.applier.harness import mailbox

    async def find(page, email, signed_out):
        if outcome == "other":
            raise mailbox.SignInNeeded(email, other=True)
        return outcome

    page = AsyncMock()
    monkeypatch.setattr("playwright.async_api.async_playwright", lambda: AsyncMock())
    monkeypatch.setattr(browser, "attach", AsyncMock())
    monkeypatch.setattr(browser, "new_tab", AsyncMock(return_value=page))
    monkeypatch.setattr(mailbox, "google_session", AsyncMock(return_value=True))
    monkeypatch.setattr(mailbox, "_find_account", find)
    caplog.set_level("DEBUG")
    assert await browser._mailbox(1, "mira@example.test") == state
    page.close.assert_awaited_once()
    assert "mira" not in caplog.text
