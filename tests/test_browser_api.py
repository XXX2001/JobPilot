"""Google and optional LinkedIn sessions in the owner's JobPilot Chrome."""

from unittest.mock import AsyncMock, MagicMock, call

import pytest

from backend.api import browser
from backend.config import settings


@pytest.fixture(autouse=True)
def native_browser_mode(monkeypatch):
    monkeypatch.setattr(settings, "JOBPILOT_CHROME_VIEW_URL", "")
    monkeypatch.setitem(settings.__dict__, "SIGNED_IN_SITES", ())


@pytest.fixture
def chrome_session(monkeypatch):
    context = MagicMock(cookies=AsyncMock(return_value=[]))
    chromium = MagicMock(
        connect_over_cdp=AsyncMock(return_value=MagicMock(contexts=[context]))
    )
    playwright = MagicMock()
    playwright.__aenter__ = AsyncMock(return_value=MagicMock(chromium=chromium))
    playwright.__aexit__ = AsyncMock(return_value=False)
    monkeypatch.setattr("playwright.async_api.async_playwright", lambda: playwright)
    monkeypatch.setattr(browser, "running_endpoint", lambda: {"port": 4242})
    return context


@pytest.mark.parametrize("enabled", [(), ("indeed",), ("linkedin", "indeed")])
def test_signed_in_sites_are_reported_without_chrome(test_app, monkeypatch, enabled):
    monkeypatch.setitem(settings.__dict__, "SIGNED_IN_SITES", enabled)
    monkeypatch.setattr(browser, "running_endpoint", lambda: pytest.fail("Chrome was asked"))
    assert test_app.get("/api/browser/signed-in-sites").json() == {
        "linkedin": "linkedin" in enabled, "indeed": "indeed" in enabled, "wttj": False}


def test_status_reports_google_login(test_app, chrome_session):
    async def cookies(url):
        if url == "https://mail.google.com":
            return [{"name": "SID", "value": "test-session"}]
        return []

    chrome_session.cookies.side_effect = cookies
    response = test_app.get("/api/browser/status")

    assert response.status_code == 200
    assert response.json() == {
        "running": True,
        "logged_in": {"google": True},
        "sessions": sessions_of(False, True),
    }


@pytest.mark.parametrize("linkedin, google", [(False, False), (True, False), (True, True)])
def test_status_reports_each_session_independently(
    test_app, chrome_session, monkeypatch, linkedin, google
):
    monkeypatch.setitem(settings.__dict__, "SIGNED_IN_SITES", ("linkedin",))

    async def cookies(url):
        if url == "https://mail.google.com" and google:
            return [{"name": "SID", "value": "test-session"}]
        if url == "https://www.linkedin.com" and linkedin:
            return [{"name": "li_at", "value": "test-session"}]
        return [{"name": "unrelated", "value": "test-session"}]

    chrome_session.cookies.side_effect = cookies
    assert test_app.get("/api/browser/status").json() == {
        "running": True,
        "logged_in": {"linkedin": linkedin, "google": google},
        "sessions": sessions_of(linkedin, google),
    }


@pytest.mark.parametrize("expires, state", [(-1, "signed_in"), (4e9, "signed_in"),
                                            (1000, "signed_out")])
async def test_a_session_counts_until_it_expires(expires, state):
    from backend.browser import sessions

    context = MagicMock(cookies=AsyncMock(
        return_value=[{"name": "li_at", "value": "secret", "expires": expires}]))
    assert await sessions.session_state(context, "linkedin") == state
    assert await sessions.session_state(context, "indeed") == "unknown"  # unproven name
    assert await sessions.session_state(context, "wttj") == "unknown"


def sessions_of(linkedin, google):
    words = {True: "signed_in", False: "signed_out"}
    return {"google": words[google], "linkedin": words[linkedin], "indeed": "unknown",
            "wttj": "unknown"}


@pytest.mark.parametrize(
    "linkedin, google", [(False, False), (True, False), (False, True), (True, True)]
)
def test_open_only_opens_missing_sign_ins(test_app, monkeypatch, linkedin, google):
    monkeypatch.setitem(settings.__dict__, "SIGNED_IN_SITES", ("linkedin",))
    logged_in = {"linkedin": linkedin, "google": google}
    monkeypatch.setattr(browser, "ensure_chrome_running", lambda _: {"port": 4242})
    found = sessions_of(linkedin, google)
    monkeypatch.setattr(browser, "_sessions", AsyncMock(return_value=found))
    open_tab = MagicMock()
    monkeypatch.setattr(browser, "_open_tab", open_tab)

    response = test_app.post("/api/browser/open")

    assert response.status_code == 200
    assert response.json() == {"running": True, "logged_in": logged_in, "sessions": found}
    expected = []
    if not linkedin:
        expected.append(call(4242, "https://www.linkedin.com/login"))
    if not google:
        expected.append(call(4242, "https://accounts.google.com/ServiceLogin?continue=https://mail.google.com/mail/"))
    assert open_tab.call_args_list == expected


def test_status_does_not_start_chrome(test_app, monkeypatch):
    monkeypatch.setattr(browser, "running_endpoint", lambda: None)
    start = MagicMock()
    monkeypatch.setattr(browser, "ensure_chrome_running", start)

    assert test_app.get("/api/browser/status").json() == {
        "running": False, "logged_in": {}, "sessions": {}}
    start.assert_not_called()


VIEW_URL = "http://127.0.0.1:6080/vnc.html?autoconnect=true"


@pytest.mark.parametrize("running", [False, True])
def test_docker_status_includes_view_and_password_location(
    test_app, monkeypatch, chrome_session, running
):
    monkeypatch.setattr(settings, "JOBPILOT_CHROME_VIEW_URL", VIEW_URL)
    monkeypatch.setattr(browser, "running_endpoint", lambda: {"port": 9222} if running else None)
    start = MagicMock()
    monkeypatch.setattr(browser, "ensure_chrome_running", start)

    response = test_app.get("/api/browser/status")

    assert response.status_code == 200
    assert response.json() == {
        "running": running,
        "logged_in": {"google": False} if running else {},
        "sessions": sessions_of(False, False) if running else {},
        "view_url": VIEW_URL,
        "view_password_hint": "data/chrome-view.password",
    }
    start.assert_not_called()


@pytest.mark.parametrize("google", [False, True])
def test_docker_open_uses_supervised_chrome_and_opens_only_missing_logins(
    test_app, monkeypatch, google
):
    monkeypatch.setitem(settings.__dict__, "SIGNED_IN_SITES", ("linkedin",))
    monkeypatch.setattr(settings, "JOBPILOT_CHROME_VIEW_URL", VIEW_URL)
    monkeypatch.setattr(browser, "running_endpoint", lambda: {"port": 9222})
    start = MagicMock()
    monkeypatch.setattr(browser, "ensure_chrome_running", start)
    monkeypatch.setattr(
        browser, "_sessions", AsyncMock(return_value=sessions_of(True, google))
    )
    open_tab = MagicMock()
    monkeypatch.setattr(browser, "_open_tab", open_tab)

    response = test_app.post("/api/browser/open")

    assert response.status_code == 200
    assert response.json() == {
        "running": True,
        "logged_in": {"linkedin": True, "google": google},
        "sessions": sessions_of(True, google),
        "view_url": VIEW_URL,
        "view_password_hint": "data/chrome-view.password",
    }
    assert open_tab.call_args_list == (
        [] if google else [call(9222, browser.LOGIN_PAGES["google"])]
    )
    start.assert_not_called()


def test_docker_open_fails_if_supervised_chrome_is_down(test_app, monkeypatch):
    monkeypatch.setattr(settings, "JOBPILOT_CHROME_VIEW_URL", VIEW_URL)
    monkeypatch.setattr(browser, "running_endpoint", lambda: None)
    start = MagicMock()
    monkeypatch.setattr(browser, "ensure_chrome_running", start)

    response = test_app.post("/api/browser/open")

    assert response.status_code == 503
    assert "docker/README.md" in response.json()["detail"]
    start.assert_not_called()


def test_docker_show_app_cannot_start_a_second_chrome(test_app, monkeypatch):
    from backend.browser import chrome

    monkeypatch.setattr(settings, "JOBPILOT_CHROME_VIEW_URL", VIEW_URL)
    monkeypatch.setattr(chrome, "running_endpoint", lambda: None)
    launch = MagicMock()
    monkeypatch.setattr(chrome.subprocess, "Popen", launch)

    assert test_app.post("/api/browser/show-app").status_code == 503
    launch.assert_not_called()


@pytest.mark.parametrize("enabled", [False, True])
def test_linkedin_is_not_a_login_page(test_app, monkeypatch, chrome_session, enabled):
    monkeypatch.setitem(settings.__dict__, "SIGNED_IN_SITES", ("linkedin",) if enabled else ())
    monkeypatch.setattr(browser, "ensure_chrome_running", lambda _: {"port": 4242})
    open_tab = MagicMock()
    monkeypatch.setattr(browser, "_open_tab", open_tab)
    expected = {"linkedin": False, "google": False} if enabled else {"google": False}
    for method, path in (("get", "/status"), ("post", "/open")):
        chrome_session.cookies.reset_mock()
        response = getattr(test_app, method)("/api/browser" + path)
        assert response.status_code == 200
        assert response.json()["logged_in"] == expected
    assert open_tab.call_args_list == [call(4242, browser.LOGIN_PAGES[site]) for site in expected]


@pytest.mark.parametrize("method, path", [("get", "/status"), ("post", "/open")])
def test_attach_blocked_returns_503(test_app, monkeypatch, chrome_session, method, path):
    from backend.browser.chrome import AttachBlocked

    monkeypatch.setattr(browser, "ensure_chrome_running", lambda _: {"port": 4242})
    monkeypatch.setattr(browser, "attach", AsyncMock(side_effect=AttachBlocked()))
    open_tab = MagicMock()
    monkeypatch.setattr(browser, "_open_tab", open_tab)
    response = getattr(test_app, method)("/api/browser" + path)
    assert response.status_code == 503
    assert response.json()["detail"] == str(AttachBlocked())
    chrome_session.cookies.assert_not_awaited()
    open_tab.assert_not_called()


def test_docker_attach_blocked_says_where_to_close_the_dialog(
    test_app, monkeypatch, chrome_session
):
    from backend.browser.chrome import AttachBlocked

    monkeypatch.setattr(settings, "JOBPILOT_CHROME_VIEW_URL", VIEW_URL)
    monkeypatch.setattr(browser, "attach", AsyncMock(side_effect=AttachBlocked()))
    response = test_app.get("/api/browser/status")
    assert response.status_code == 503
    assert response.json()["detail"].endswith(VIEW_URL)


async def test_read_jobs_opens_and_attaches_nothing_by_default(monkeypatch):
    from backend.monitor import linkedin_detail

    endpoint = MagicMock(return_value={"port": 4242})
    playwright = MagicMock()
    monkeypatch.setattr(linkedin_detail, "running_endpoint", endpoint)
    monkeypatch.setattr("playwright.async_api.async_playwright", playwright)
    assert await linkedin_detail.read_jobs(["https://www.linkedin.com/jobs/view/1/"]) == {}
    endpoint.assert_not_called()
    playwright.assert_not_called()


async def test_read_jobs_reports_a_blocked_attach(monkeypatch, chrome_session, caplog):
    from backend.browser.chrome import AttachBlocked
    from backend.monitor import linkedin_detail

    monkeypatch.setitem(settings.__dict__, "SIGNED_IN_SITES", ("linkedin",))
    monkeypatch.setattr(linkedin_detail, "running_endpoint", lambda: {"port": 4242})
    attach = AsyncMock(side_effect=AttachBlocked())
    monkeypatch.setattr(linkedin_detail, "attach", attach)
    assert await linkedin_detail.read_jobs(["https://www.linkedin.com/jobs/view/1/"]) == {}
    attach.assert_awaited_once()
    assert "Close the open dialog box" in caplog.text
    chrome_session.cookies.assert_not_awaited()
    chrome_session.new_page.assert_not_called()


def test_a_switch_counts_at_once_and_is_remembered(test_app, monkeypatch):
    from backend.applier.site_policy import may_automate

    monkeypatch.setitem(settings.__dict__, "SIGNED_IN_SITES", ("indeed",))
    url = "/api/browser/signed-in-sites"
    assert test_app.put(url, json={"wttj": True}).json() == {
        "linkedin": False, "indeed": True, "wttj": True}
    assert may_automate("https://www.welcometothejungle.com/jobs")
    test_app.put(url, json={"indeed": False})
    assert test_app.get(url).json() == {"linkedin": False, "indeed": False, "wttj": True}
    for wrong in ({"monster": True}, {"wttj": "yes"}):
        assert test_app.put(url, json=wrong).status_code == 422
    assert test_app.get(url).json()["wttj"]


def test_a_switch_needs_the_local_session(test_app):
    test_app.cookies.clear()
    assert test_app.put("/api/browser/signed-in-sites", json={"linkedin": True}).status_code == 401
    assert not test_app.get("/api/browser/signed-in-sites").json()["linkedin"]


def test_sign_in_pages_are_not_opened_twice(monkeypatch):
    monkeypatch.setattr(browser, "_open_sites", lambda port: {"google", "indeed", "other"})
    opened = MagicMock()
    monkeypatch.setattr(browser, "_open_tab", opened)
    assert browser.open_sign_in_pages(4242, {"google", "linkedin", "indeed"}) == ["linkedin"]
    opened.assert_called_once_with(4242, "https://www.linkedin.com/login")
