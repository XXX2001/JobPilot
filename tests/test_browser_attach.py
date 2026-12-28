"""Apply runs use the owner's JobPilot Chrome when it is running, and never close it."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from backend.browser import chrome


async def test_open_context_attaches_to_the_running_chrome(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(chrome, "running_endpoint", lambda: {"port": 4242})
    pw = MagicMock()
    session = MagicMock()
    pw.chromium.connect_over_cdp = AsyncMock(return_value=MagicMock(contexts=[session]))
    pw.chromium.launch_persistent_context = AsyncMock()
    assert await chrome.open_context(pw, tmp_path, []) == (session, True)
    pw.chromium.connect_over_cdp.assert_awaited_once_with(
        "http://127.0.0.1:4242", timeout=10_000, no_defaults=True
    )
    pw.chromium.launch_persistent_context.assert_not_awaited()


def session_of(*names):
    """A context of the JobPilot Chrome that holds these cookies."""
    cookies = [{"name": name, "value": "secret", "expires": -1} for name in names]
    return MagicMock(cookies=AsyncMock(return_value=cookies))


async def test_open_context_starts_the_jobpilot_chrome_not_a_site_profile(monkeypatch, tmp_path):
    monkeypatch.setattr(chrome, "running_endpoint", lambda: None)
    monkeypatch.setattr(chrome, "_start_for_run", lambda: {"port": 77})
    monkeypatch.setattr(chrome.shutil, "which", lambda name: "/usr/bin/" + name)
    pw, session = MagicMock(), session_of("li_at")
    pw.chromium.connect_over_cdp = AsyncMock(return_value=MagicMock(contexts=[session]))
    pw.chromium.launch_persistent_context = AsyncMock()
    for site in ("jobs_example_com", "linkedin_com"):
        assert await chrome.open_context(pw, tmp_path / site, []) == (session, True)
    pw.chromium.launch_persistent_context.assert_not_awaited()


@pytest.mark.parametrize("site", ["linkedin_com", "fr_indeed_com", "welcometothejungle_com"])
async def test_a_signed_in_site_never_gets_a_profile_of_its_own(monkeypatch, tmp_path, site):
    monkeypatch.undo()
    monkeypatch.setattr(chrome, "running_endpoint", lambda: None)
    monkeypatch.setattr(chrome.shutil, "which", lambda name: None)
    pw = MagicMock()
    pw.chromium.launch_persistent_context = AsyncMock(return_value="ctx")
    with pytest.raises(RuntimeError, match="not installed"):
        await chrome.open_context(pw, tmp_path / site, [])
    pw.chromium.launch_persistent_context.assert_not_awaited()
    # Without Google Chrome, an employer's site still works as before.
    assert await chrome.open_context(pw, tmp_path / "jobs_example_com", []) == ("ctx", False)


async def test_a_lost_session_pauses_the_site_and_is_told_once(monkeypatch, tmp_path):
    from backend.applier.site_policy import BlockedSite
    from backend.browser import choices

    told = AsyncMock()
    monkeypatch.setattr("backend.monitor.notify.notify_text", told)
    monkeypatch.setattr(chrome, "running_endpoint", lambda: {"port": 4242})
    pw = MagicMock()

    async def run(site, *cookies):
        browser = MagicMock(contexts=[session_of(*cookies)])
        pw.chromium.connect_over_cdp = AsyncMock(return_value=browser)
        return await chrome.open_context(pw, tmp_path / site, [])

    for _ in range(3):
        with pytest.raises(BlockedSite, match="LinkedIn is paused.*jobpilot setup"):
            await run("linkedin_com")
    assert told.await_count == 1 and "LinkedIn" not in str(told.await_args)
    await run("jobs_example_com")
    await run("fr_indeed_com")  # not known, so never paused
    await run("linkedin_com", "li_at")
    assert choices.paused_sites() == set()
    with pytest.raises(BlockedSite):
        await run("linkedin_com")
    assert told.await_count == 2


async def test_fill_only_failure_closes_the_tab_not_the_owners_session(monkeypatch):
    from backend.applier.form_filler import PlaywrightFormFiller

    page = MagicMock()
    page.goto = AsyncMock(side_effect=RuntimeError("navigation failed"))
    page.close = AsyncMock()
    context = MagicMock()
    context.new_page = AsyncMock(return_value=page)
    context.close = AsyncMock()

    async def open_context(pw, profile_dir, args):
        return context, True

    started = MagicMock()
    started.stop = AsyncMock()
    monkeypatch.setattr(chrome, "open_context", open_context)
    monkeypatch.setattr(
        "playwright.async_api.async_playwright",
        lambda: MagicMock(start=AsyncMock(return_value=started)),
    )
    with pytest.raises(RuntimeError, match="navigation failed"):
        await PlaywrightFormFiller(llm_client=MagicMock()).fill_only(
            apply_url="https://example.com/apply"
        )
    page.close.assert_awaited_once()
    context.close.assert_not_awaited()


async def test_save_session_never_dumps_the_owners_cookies(monkeypatch):
    from backend.applier import captcha_handler

    monkeypatch.setattr("backend.browser.chrome.running_endpoint", lambda: {"port": 1})
    page = MagicMock()
    page.context.storage_state = AsyncMock()
    await captcha_handler.save_session(page)
    page.context.storage_state.assert_not_awaited()


async def test_attach_listens_without_answering_dialogs():
    contexts = [MagicMock(), MagicMock()]
    browser = MagicMock(contexts=contexts)
    pw = MagicMock(chromium=MagicMock(connect_over_cdp=AsyncMock(return_value=browser)))
    assert await chrome.attach(pw, "http://127.0.0.1:4242", timeout_s=3) is browser
    pw.chromium.connect_over_cdp.assert_awaited_once_with(
        "http://127.0.0.1:4242", timeout=3000, no_defaults=True
    )
    for context in contexts:
        context.on.assert_called_once()
        event, listener = context.on.call_args.args
        assert event == "dialog" and listener.__name__ != "<lambda>"
        dialog = MagicMock()
        listener(dialog)
        assert dialog.mock_calls == []


async def test_attach_only_translates_timeouts():
    from playwright.async_api import Error
    from playwright.async_api import TimeoutError as PlaywrightTimeoutError

    pw = MagicMock()
    pw.chromium.connect_over_cdp = AsyncMock(side_effect=PlaywrightTimeoutError("timed out"))
    with pytest.raises(chrome.AttachBlocked, match="Close the open dialog box"):
        await chrome.attach(pw, "http://127.0.0.1:4242")
    for error in (Error("connection refused"), RuntimeError("failed"), TimeoutError("socket")):
        pw.chromium.connect_over_cdp = AsyncMock(side_effect=error)
        with pytest.raises(type(error)) as caught:
            await chrome.attach(pw, "http://127.0.0.1:4242")
        assert caught.value is error


async def test_attach_bounds_a_connection_that_ignores_its_timeout():
    async def stalled(*args, **kwargs):
        await asyncio.sleep(30)

    pw = MagicMock(chromium=MagicMock(connect_over_cdp=AsyncMock(side_effect=stalled)))
    started = time.monotonic()
    with pytest.raises(chrome.AttachBlocked, match="Close the open dialog box"):
        await chrome.attach(pw, "http://127.0.0.1:4242", timeout_s=0.01)
    assert time.monotonic() - started < 3


def test_chrome_flags_do_not_hide_automation():
    root = Path(__file__).resolve().parents[1]
    assert not any("AutomationControlled" in flag for flag in chrome.FLAGS)
    for file in ("browser/chrome.py", "applier/form_filler.py", "applier/captcha_handler.py",
                 "applier/harness/runner.py"):
        source = (root / "backend" / file).read_text()
        assert "AutomationControlled" not in source
        assert "playwright_stealth" not in source
    assert "--disable-infobars" not in (root / "backend/applier/form_filler.py").read_text()


@pytest.fixture
async def owner_chrome(tmp_path, monkeypatch):
    from backend.config import settings

    if shutil.which(chrome.CHROME) is None:
        pytest.skip("Chrome is not installed")
    monkeypatch.setattr(settings, "JOBPILOT_CHROME_VIEW_URL", "")
    profile = tmp_path / "profile"
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    (profile / "Default").mkdir(parents=True)
    (profile / chrome.choices.MARKER).touch()
    (profile / "Default" / "Preferences").write_text(json.dumps({
        "download": {"default_directory": str(downloads), "prompt_for_download": False},
    }))
    endpoint = None
    try:
        endpoint = await asyncio.to_thread(
            chrome.ensure_chrome_running,
            profile,
            # basic: a throwaway profile must not write to the developer's keyring
            extra_args=["--headless=new", "--password-store=basic"],
        )
        yield endpoint, downloads
    finally:
        if endpoint:
            with contextlib.suppress(Exception):
                await asyncio.to_thread(chrome.close_chrome, endpoint["ws"])
        if not await asyncio.to_thread(chrome.wait_gone, profile):
            for pid in chrome.my_chrome_pids(profile):
                with contextlib.suppress(ProcessLookupError):
                    os.kill(pid, signal.SIGKILL)
            assert await asyncio.to_thread(chrome.wait_gone, profile)


@pytest.fixture
async def local_page():
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/file":
                body = b"owner download\n"
                self.send_response(200)
                self.send_header("Content-Disposition", 'attachment; filename="owner.txt"')
                self.send_header("Content-Type", "text/plain")
            else:
                body = b'<a id="download" href="/file" download="owner.txt">Download</a>'
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/"
    finally:
        await asyncio.to_thread(server.shutdown)
        server.server_close()
        thread.join()


class OwnerCDP:
    """Keep the owner's commands independent of Playwright's connection."""

    def __init__(self, ws):
        self.ws = ws
        self.pending = {}
        self.events = []
        self.next_id = 0
        self.session = None

    async def receive(self):
        async for message in self.ws:
            data = json.loads(message)
            if "id" in data:
                self.pending.pop(data["id"]).set_result(data)
            else:
                self.events.append(data)

    async def command(self, method, **params):
        self.next_id += 1
        ident = self.next_id
        future = asyncio.get_running_loop().create_future()
        self.pending[ident] = future
        data = {"id": ident, "method": method, "params": params}
        if self.session:
            data["sessionId"] = self.session
        await self.ws.send(json.dumps(data))
        response = await asyncio.wait_for(asyncio.shield(future), 10)
        assert "error" not in response, response
        return response.get("result", {})

    async def event(self, method):
        async with asyncio.timeout(10):
            while not any(e.get("method") == method for e in self.events):
                await asyncio.sleep(0.02)


@pytest.fixture
async def owner(owner_chrome, local_page):
    from websockets.asyncio.client import connect

    endpoint, _ = owner_chrome
    async with connect(endpoint["ws"], max_size=None) as ws:
        cdp = OwnerCDP(ws)
        reader = asyncio.create_task(cdp.receive())
        try:
            target = await cdp.command("Target.createTarget", url="about:blank")
            attached = await cdp.command(
                "Target.attachToTarget", targetId=target["targetId"], flatten=True
            )
            cdp.session = attached["sessionId"]
            await cdp.command("Page.enable")
            await cdp.command("Page.navigate", url=local_page)
            await cdp.event("Page.loadEventFired")
            yield cdp
        finally:
            reader.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await reader


async def _open_owner_dialog(owner):
    await owner.command(
        "Runtime.evaluate", expression="setTimeout(() => window.answer = confirm('Owner?'), 0)"
    )
    await owner.event("Page.javascriptDialogOpening")


def _dialog_was_closed(owner):
    return any(e.get("method") == "Page.javascriptDialogClosed" for e in owner.events)


async def test_attach_leaves_owner_dialog_open(owner_chrome, owner):
    from playwright.async_api import async_playwright

    async with async_playwright() as pw:
        await chrome.attach(pw, owner_chrome[0]["ws"])
        await _open_owner_dialog(owner)
        await asyncio.sleep(1)
        assert not _dialog_was_closed(owner)
        await owner.command("Page.handleJavaScriptDialog", accept=True)
        result = await owner.command("Runtime.evaluate", expression="window.answer")
        assert result["result"]["value"] is True


async def test_attach_keeps_owner_download(owner_chrome, owner):
    from playwright.async_api import async_playwright

    endpoint, downloads = owner_chrome
    file = downloads / "owner.txt"
    async with async_playwright() as pw:
        await chrome.attach(pw, endpoint["ws"])
        await owner.command(
            "Runtime.evaluate", expression="document.querySelector('#download').click()",
            userGesture=True,
        )
        async with asyncio.timeout(10):
            while not file.exists():
                await asyncio.sleep(0.05)
        assert file.read_bytes() == b"owner download\n"
    assert file.read_bytes() == b"owner download\n"
    assert sorted(p.name for p in downloads.iterdir()) == ["owner.txt"]


async def test_new_tab_works_behind_the_owners_tab(owner_chrome, owner, local_page):
    from playwright.async_api import async_playwright

    async with async_playwright() as pw:
        browser = await chrome.attach(pw, owner_chrome[0]["ws"])
        page = await chrome.new_tab(browser.contexts[0])
        await page.goto(local_page)
        await owner.command("Page.bringToFront")
        await page.evaluate("() => { document.body.onclick = () => { window.hit = true } }")
        await page.click("body", timeout=3000, position={"x": 1, "y": 1})
        assert await page.evaluate("window.hit") is True
        # The owner's tab stayed in front: JobPilot's opened behind it.
        # The owner's tabs keep Chrome's own behaviour: they are hidden when they are behind.
        await page.bring_to_front()
        state = await owner.command("Runtime.evaluate", expression="document.visibilityState")
        assert state["result"]["value"] == "hidden"


async def test_new_tab_leaves_the_owners_tab_in_front(owner_chrome, owner, local_page):
    from playwright.async_api import async_playwright

    async def state():
        found = await owner.command("Runtime.evaluate", expression="document.visibilityState")
        return found["result"]["value"]

    await owner.command("Page.bringToFront")
    async with async_playwright() as pw:
        browser = await chrome.attach(pw, owner_chrome[0]["ws"])
        context = browser.contexts[0]
        before = len(context.pages)
        first, second = await asyncio.gather(chrome.new_tab(context), chrome.new_tab(context))
        assert first is not second and len(context.pages) == before + 2
        await first.goto(local_page)
        await first.click("body", timeout=3000, position={"x": 1, "y": 1})
        assert await state() == "visible"
        await first.close()
        await second.close()
        assert await state() == "visible" and len(context.pages) == before


async def test_attach_times_out_with_open_dialog(owner_chrome, owner):
    from playwright.async_api import async_playwright

    await _open_owner_dialog(owner)
    async with async_playwright() as pw:
        started = time.monotonic()
        with pytest.raises(chrome.AttachBlocked, match="Close the open dialog box"):
            await chrome.attach(pw, owner_chrome[0]["ws"], timeout_s=2)
        assert time.monotonic() - started < 6
        assert not _dialog_was_closed(owner)
    assert not _dialog_was_closed(owner)
    await owner.command("Page.handleJavaScriptDialog", accept=True)
    result = await owner.command("Runtime.evaluate", expression="window.answer")
    assert result["result"]["value"] is True


DIALOG_PAGE = """
<input id=a onchange="alert('Please check your phone number')">
<button id=send onclick="window.sent = confirm('Send it?')">Send</button>
<button id=late onclick="setTimeout(() => { alert('Your session ends soon') }, 0)">Later</button>
<button id=pop onclick="window.child = window.open('about:blank')">Open</button>
"""


async def test_jobpilot_tab_survives_page_dialogs(owner_chrome, owner):
    from playwright.async_api import async_playwright

    async with async_playwright() as pw:
        browser = await chrome.attach(pw, owner_chrome[0]["ws"])
        page = await chrome.new_tab(browser.contexts[0])
        await page.set_content(DIALOG_PAGE)
        page.set_default_timeout(5000)
        await page.fill("#a", "1")
        await page.click("#send")  # the change event raises the first dialog
        await page.click("#late")
        await page.wait_for_timeout(300)
        # Refused, never accepted: nothing is sent without the owner.
        assert await page.evaluate("window.sent") is False
        note = chrome.dialog_note(page)
        assert "check your phone number" in note and "Send it?" in note and "session ends" in note

        async with page.expect_popup() as opened:
            await page.click("#pop")
        popup = await opened.value
        await popup.evaluate("setTimeout(() => { window.answer = confirm('Popup?') }, 0)")
        await popup.wait_for_function("window.answer === false", timeout=5000)
        assert "Popup?" in chrome.dialog_note(page)


@pytest.mark.parametrize("final", [False, True])
async def test_the_owner_answers_dialogs_on_their_turn(owner_chrome, owner, final):
    from playwright.async_api import async_playwright

    async with async_playwright() as pw:
        browser = await chrome.attach(pw, owner_chrome[0]["ws"])
        page = await chrome.new_tab(browser.contexts[0])
        await page.set_content(DIALOG_PAGE)
        dialogs = []
        page.on("dialog", lambda dialog: dialogs.append(dialog))
        turn = contextlib.nullcontext() if final else chrome.owner_answers(page)
        if final:
            chrome.hand_over(page)
        with turn:
            await page.evaluate("setTimeout(() => { window.sent = confirm('Send it?') }, 0)")
            await asyncio.sleep(1)
            await dialogs[0].accept()  # still open: the owner's answer counts
            assert await page.evaluate("window.sent") is True
        if not final:
            await page.click("#send", timeout=5000)
            assert await page.evaluate("window.sent") is False


@pytest.mark.parametrize("mode", ["assisted", "auto"])
async def test_a_blocked_chrome_stops_every_tier(monkeypatch, mode):
    from backend.applier.assisted_apply import AssistedApplyStrategy
    from backend.applier.auto_apply import AutoApplyStrategy
    from backend.config import settings

    monkeypatch.setattr(settings, "DECISION_MODEL_URL", "")
    monkeypatch.setattr(settings, "APPLY_TIER1_ENABLED", True)
    strategy = (AssistedApplyStrategy if mode == "assisted" else AutoApplyStrategy)()
    blocked = AsyncMock(side_effect=chrome.AttachBlocked())
    strategy._form_filler = MagicMock(fill_only=blocked, fill_and_submit=blocked)
    tier2 = AsyncMock()
    monkeypatch.setattr(strategy, "_browser_use_apply", tier2, raising=False)
    monkeypatch.setattr(strategy, "_browser_use_fill", tier2, raising=False)
    kwargs = {"job_id": 1} if mode == "auto" else {}
    result = await strategy.apply(
        apply_url="https://jobs.example.com/a", full_name="Ada", email="ada@example.com",
        phone="", location="", **kwargs,
    )
    assert result.status == "failed" and "Close the open dialog box" in result.message
    tier2.assert_not_awaited()


async def test_dialog_left_open_is_seen_and_not_closed(owner_chrome, owner):
    from playwright.async_api import async_playwright

    async with async_playwright() as pw:
        browser = await chrome.attach(pw, owner_chrome[0]["ws"])
        page = await chrome.new_tab(browser.contexts[0])
        await page.set_content(DIALOG_PAGE)
        assert await chrome.dialog_left_open(page) is False
        dialogs = []
        page.on("dialog", lambda dialog: dialogs.append(dialog))
        with chrome.owner_answers(page):
            await page.evaluate("setTimeout(() => { window.sent = confirm('Send it?') }, 0)")
            await asyncio.sleep(1)
        assert await chrome.dialog_left_open(page) is True
        await dialogs[0].accept()  # it was still there for the owner
        assert await chrome.dialog_left_open(page) is False
        assert await page.evaluate("window.sent") is True


@pytest.mark.parametrize("mode", ["assisted", "auto"])
async def test_a_blocked_destination_stops_every_tier(monkeypatch, mode):
    from backend.applier.assisted_apply import AssistedApplyStrategy
    from backend.applier.auto_apply import AutoApplyStrategy
    from backend.applier.site_policy import refuse_blocked_site
    from backend.config import settings

    monkeypatch.setattr(settings, "DECISION_MODEL_URL", "")
    monkeypatch.setattr(settings, "APPLY_TIER1_ENABLED", True)
    strategy = (AssistedApplyStrategy if mode == "assisted" else AutoApplyStrategy)()

    async def redirected(*args, **kwargs):
        refuse_blocked_site("https://fr.indeed.com/viewjob?jk=1")

    strategy._form_filler = MagicMock(fill_only=redirected, fill_and_submit=redirected)
    tier2 = AsyncMock()
    monkeypatch.setattr(strategy, "_browser_use_apply", tier2, raising=False)
    monkeypatch.setattr(strategy, "_browser_use_fill", tier2, raising=False)
    result = await strategy.apply(
        apply_url="https://jobs.example.com/a", full_name="Ada", email="ada@example.com",
        phone="", location="", **({"job_id": 1} if mode == "auto" else {}),
    )
    assert result.status == "failed" and "Indeed" in result.message
    tier2.assert_not_awaited()


needs_proc = pytest.mark.skipif(not Path("/proc/self/cmdline").exists(), reason="needs /proc")


@needs_proc
@pytest.mark.parametrize("zombie", [False, True])
def test_crashed_chrome_does_not_block_a_new_one(tmp_path, monkeypatch, zombie):
    (tmp_path / chrome.choices.MARKER).touch()
    lock = tmp_path / "SingletonLock"
    dead = subprocess.Popen(["true"])
    if zombie:  # Nobody has read its end yet.
        while chrome._alive(dead.pid):
            time.sleep(0.01)
    else:
        dead.wait()
    monkeypatch.setattr(chrome, "CHROME", "false")
    lock.symlink_to(f"{socket.gethostname()}-{dead.pid}")
    (tmp_path / "SingletonSocket").symlink_to("/tmp/gone/SingletonSocket")
    (tmp_path / "DevToolsActivePort").write_text("1\n/devtools/browser/old")
    with pytest.raises(RuntimeError, match="Chrome exited"):  # it was started; "false" ends at once
        chrome.ensure_chrome_running(tmp_path)
    assert not lock.is_symlink() and not (tmp_path / "SingletonSocket").is_symlink()
    dead.wait()


@needs_proc
@pytest.mark.parametrize("target", ["live", "no-number", "", "file"])
def test_a_doubtful_lock_stays_and_the_owner_is_told(tmp_path, monkeypatch, target):
    monkeypatch.setattr(chrome.subprocess, "Popen", lambda *a, **k: pytest.fail("Chrome started"))
    (tmp_path / chrome.choices.MARKER).touch()
    lock = tmp_path / "SingletonLock"
    if target == "file":
        lock.touch()
    else:  # A live program that shows no profile in its command: this one.
        lock.symlink_to(f"{socket.gethostname()}-{os.getpid()}" if target == "live"
                        else target or "nothing")
    with pytest.raises(RuntimeError, match="SingletonLock"):
        chrome.ensure_chrome_running(tmp_path)
    assert os.path.lexists(lock)


@needs_proc
@pytest.mark.parametrize("name", ["profile", "my profile"])
def test_a_chrome_opened_on_a_page_is_seen_as_live(tmp_path, name):
    """Chrome shows its command as one text: the page follows the folder after a space."""
    profile = tmp_path / name
    profile.mkdir()
    lock = profile / "SingletonLock"
    live = subprocess.Popen(
        [f"chrome --user-data-dir={profile} https://example.org/", "30"], executable="sleep")
    try:
        lock.symlink_to(f"{socket.gethostname()}-{live.pid}")
        while not chrome.my_chrome_pids(profile, main=True):
            assert live.poll() is None
            time.sleep(0.01)
        assert not chrome.my_chrome_pids(tmp_path / "my") and not chrome.my_chrome_pids(tmp_path)
        with pytest.raises(RuntimeError, match="close it first"):
            chrome._clear_stale_lock(profile)
        assert lock.is_symlink()
    finally:
        live.kill()
        live.wait()


@needs_proc
def test_the_lock_of_a_live_chrome_is_never_removed(tmp_path, monkeypatch):
    monkeypatch.setattr(chrome, "CHROME", "false")
    (tmp_path / chrome.choices.MARKER).touch()
    lock = tmp_path / "SingletonLock"
    live = subprocess.Popen(
        [sys.executable, "-c", "input()", f"--user-data-dir={tmp_path}"], stdin=subprocess.PIPE)
    try:
        lock.symlink_to(f"{socket.gethostname()}-{live.pid}")
        while not chrome.my_chrome_pids(tmp_path):
            time.sleep(0.01)
        with pytest.raises(RuntimeError, match="close it first"):
            chrome.ensure_chrome_running(tmp_path)
        assert lock.is_symlink()
        assert not chrome.my_chrome_pids(tmp_path.with_name(tmp_path.name[:-1]))
    finally:
        live.communicate(b"\n")
    lock.unlink()
    lock.symlink_to("another-computer-12")
    with pytest.raises(RuntimeError, match="another-computer"):
        chrome.ensure_chrome_running(tmp_path)
    assert lock.is_symlink()


async def test_sign_ins_survive_a_stop_and_a_crash(owner_chrome):
    """A real Chrome: closed over CDP, started, killed, started and attached to again."""
    from playwright.async_api import async_playwright

    first, downloads = owner_chrome
    profile = downloads.parent / "profile"
    args = ["--headless=new", "--password-store=basic"]
    async with async_playwright() as pw:
        context = (await chrome.attach(pw, first["ws"])).contexts[0]
        await context.add_cookies([{"name": "li_at", "value": "x", "url": "https://jobs.example.com",
                                    "expires": time.time() + 9999}])
        await asyncio.to_thread(chrome.close_chrome, first["ws"])
        assert await asyncio.to_thread(chrome.wait_gone, profile)

        async def restart():
            endpoint = await asyncio.to_thread(
                chrome.ensure_chrome_running, profile, extra_args=args)
            context = (await chrome.attach(pw, endpoint["ws"])).contexts[0]
            assert [c["name"] for c in await context.cookies("https://jobs.example.com")] == [
                "li_at"]
            page = await chrome.new_tab(context)
            await page.close()
            return endpoint

        await restart()
        for pid in chrome.my_chrome_pids(profile, main=True):
            os.kill(pid, signal.SIGKILL)
        assert await asyncio.to_thread(chrome.wait_gone, profile)
        assert (profile / "SingletonLock").is_symlink()
        last = await restart()
    await asyncio.to_thread(chrome.close_chrome, last["ws"])
    assert await asyncio.to_thread(chrome.wait_gone, profile)


def test_two_starts_at_once_give_one_chrome(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    launched = []

    def launch(data_dir, *args):
        time.sleep(0.3)
        launched.append(data_dir)
        return {"port": 5, "reused": False}

    monkeypatch.setattr(chrome, "_launch", launch)
    monkeypatch.setattr(chrome, "_active", lambda _: {"port": 5} if launched else None)
    with ThreadPoolExecutor(2) as pool:
        found = list(pool.map(chrome.ensure_chrome_running, [tmp_path / "p"] * 2))
    assert len(launched) == 1 and sorted(f["reused"] for f in found) == [False, True]
