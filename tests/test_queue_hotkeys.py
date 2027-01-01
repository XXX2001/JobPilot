"""Queue shortcuts against the built frontend, with local mock data only."""

import asyncio
import os
import re
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest
import pytest_asyncio
from playwright.async_api import async_playwright, expect

BUILD = Path(__file__).resolve().parents[1] / "frontend" / "build"
pytestmark = pytest.mark.asyncio(loop_scope="module")


class FrontendHandler(SimpleHTTPRequestHandler):
    def do_GET(self):
        if not Path(self.translate_path(self.path)).is_file():
            self.path = "/index.html"
        super().do_GET()

    def log_message(self, format, *args):
        pass


@pytest.fixture(scope="module")
def frontend_url():
    if not (BUILD / "index.html").is_file():
        assert not os.environ.get("CI"), "CI must build the frontend before the backend tests"
        pytest.skip("Build the frontend with npm run build first")
    server = ThreadingHTTPServer(
        ("127.0.0.1", 0), partial(FrontendHandler, directory=str(BUILD))
    )
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


@pytest_asyncio.fixture(scope="module")
async def browser(frontend_url):
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        yield browser
        await browser.close()


@pytest_asyncio.fixture(loop_scope="module")
async def queue(browser, frontend_url):
    page = await browser.new_page(viewport={"width": 1280, "height": 900})
    state = SimpleNamespace(
        page=page, url=frontend_url, writes=[], release_review=asyncio.Event(),
        forms={}, refuse=None,
    )
    matches = [
        {
            "id": job_id,
            "job_id": job_id,
            "score": 90,
            "job": {
                "id": job_id,
                "title": f"Example role {job_id}",
                "company": "Example Company",
                "url": f"https://example.invalid/jobs/{job_id}",
                "apply_method": "easy_apply",
                "description": "Invented job for keyboard tests.",
            },
        }
        for job_id in (101, 102)
    ]

    async def route_request(route):
        request = route.request
        path = urlsplit(request.url).path
        if not request.url.startswith(frontend_url + "/"):
            await route.abort()
            return
        if not path.startswith("/api/"):
            await route.continue_()
            return
        if request.method != "GET":
            state.writes.append((request.method, path, request.post_data_json))
        if path == "/api/prepare" and request.method == "POST" and state.refuse:
            await route.fulfill(status=409, json=state.refuse)
            return
        if path == "/api/queue":
            payload = {"matches": matches, "total": len(matches)}
        elif path == "/api/prepare":
            payload = state.forms
        elif path == "/api/browser/signed-in-sites":
            payload = {"linkedin": False, "indeed": False}
        elif path == "/api/autopilot":
            payload = {"on": False, "source": "off", "paused": False}
        elif path == "/api/settings/status":
            payload = {"auto_submit_enabled": True}
        elif path == "/api/queue/status":
            payload = {"running": False, "last_status": None}
        elif path.endswith("/diff"):
            payload = {"diff": [], "document_id": 501, "letter_document_id": None}
        elif path == "/api/applications/101/review-state":
            await state.release_review.wait()
            payload = {
                "job_id": 101,
                "review_id": "example-review",
                "revision": 1,
                "filled_fields": {},
            }
        else:
            payload = {}
        await route.fulfill(json=payload)

    state.matches = matches
    await page.route("**/*", route_request)
    await page.route_web_socket("**/*", lambda ws: None)
    try:
        yield state
    finally:
        state.release_review.set()
        await page.close()


async def open_queue(queue, pending=False):
    if pending:
        await queue.page.add_init_script(
            "sessionStorage.setItem('jobpilot:pending-reviews', '[101]')"
        )
    await queue.page.goto(queue.url + "/queue")
    await expect(queue.page.get_by_role("button", name="Review & Apply (2) →")).to_be_visible()


async def settle_keys(page):
    await page.evaluate("() => new Promise(requestAnimationFrame)")
    await page.evaluate("() => fetch('/api/test-barrier')")


async def test_queue_and_review_shortcuts(queue):
    await open_queue(queue)
    page = queue.page
    selected = re.compile(r".*bg-primary/10.*", re.S)
    await page.keyboard.press("j")  # The focused row opens.
    card = page.locator("main .ring-2")
    await expect(card).to_contain_text("Example role 101")
    await expect(page.get_by_role("button", name="Auto", exact=True).first).to_have_class(selected)
    await page.keyboard.press("m")
    await expect(card.get_by_role("button", name="Manual")).to_have_class(selected)
    await page.keyboard.press("Enter")
    await expect(page.get_by_text("Reviewing 1 of 2")).to_be_visible()
    await page.keyboard.press("1")
    await expect(page.get_by_text("Reviewing 2 of 2")).to_be_visible()
    await expect(page.locator("main .bg-green-500")).to_have_count(1)

    # Selection keys must not change modes or skip jobs during CV review.
    await page.keyboard.press("a")
    await page.keyboard.press("s")
    await settle_keys(page)
    assert queue.writes == []
    await page.keyboard.press("ArrowLeft")
    await expect(page.get_by_text("Manual apply", exact=True)).to_be_visible()
    await page.keyboard.press("1")
    await page.keyboard.press("1")
    await expect(page.get_by_text("2 jobs approved · 0 skipped")).to_be_visible()


async def test_scan_disables_selection_shortcuts(queue):
    """The cards are replaced by the progress view, so no key may act on them."""
    await open_queue(queue)
    page = queue.page
    await page.keyboard.press("j")
    await expect(page.locator("main .ring-2")).to_contain_text("Example role 101")
    await page.get_by_role("button", name="Scan for Jobs").click()
    await expect(page.get_by_role("button", name="Skip", exact=True)).to_have_count(0)
    await page.evaluate("document.activeElement.blur()")
    for key in ["s", "a", "m", "Enter"]:
        await page.keyboard.press(key)
    await settle_keys(page)
    assert [path for _, path, _ in queue.writes] == ["/api/queue/refresh"]
    await expect(page.get_by_text("Reviewing 1 of")).to_have_count(0)


async def test_enter_on_button_only_activates_button(queue):
    await open_queue(queue)
    page = queue.page
    await page.keyboard.press("j")
    manual = page.get_by_role("button", name="Manual", exact=True).first
    await manual.focus()
    await page.keyboard.press("Enter")
    await expect(manual).to_have_class(re.compile(r".*bg-primary/10.*", re.S))
    await expect(page.get_by_role("button", name="Review & Apply (2) →")).to_be_visible()
    await expect(page.get_by_text("Reviewing 1 of 2")).to_have_count(0)
    assert queue.writes == []


@pytest.mark.parametrize("review", [False, True], ids=["selection", "cv-review"])
async def test_confirmation_blocks_keys_and_help_escape(queue, review):
    await open_queue(queue, pending=True)
    page = queue.page
    await page.keyboard.press("j")
    await expect(page.locator("main .ring-2")).to_contain_text("Example role 101")
    if review:
        await page.keyboard.press("Enter")
        await expect(page.get_by_text("Reviewing 1 of 2")).to_be_visible()

    queue.release_review.set()
    dialog = page.get_by_role("dialog", name="Confirm Auto Apply")
    await expect(dialog).to_be_visible()
    await dialog.get_by_role("button", name="Cancel", exact=True).focus()
    for key in ["j", "k", "a", "m", "s", "1", "2", "3", "ArrowRight", "ArrowLeft"]:
        await page.keyboard.press(key)
    # Use the dialog itself to exercise the page's Enter guard.
    await dialog.focus()
    await page.keyboard.press("Enter")
    await settle_keys(page)
    assert queue.writes == []
    if review:
        await expect(page.get_by_text("Reviewing 1 of 2")).to_be_visible()
        await expect(page.locator("main .bg-green-500, main .bg-yellow-500")).to_have_count(0)
    else:
        await expect(page.locator("main .ring-2")).to_contain_text("Example role 101")
        await expect(page.get_by_role("button", name="Auto", exact=True).first).to_have_class(
            re.compile(r".*bg-primary/10.*", re.S)
        )
        await expect(page.get_by_role("button", name="Review & Apply (2) →")).to_be_visible()

    await page.keyboard.press("?")
    help_dialog = page.get_by_role("dialog", name="Keyboard shortcuts")
    await expect(help_dialog).to_be_visible()
    await expect(help_dialog.get_by_role("button", name="Close", exact=True)).to_be_focused()
    await page.keyboard.press("Escape")
    await expect(help_dialog).to_have_count(0)
    await settle_keys(page)
    await expect(dialog).to_be_visible()
    assert queue.writes == []

    # A second Escape still cancels the application confirmation.
    await page.keyboard.press("Escape")
    await expect(dialog).to_have_count(0)
    assert len(queue.writes) == 1
    method, path, body = queue.writes[0]
    assert (method, path) == ("POST", "/api/applications/101/review-decision")
    assert body["decision"] == "cancel"


ON = {"requests": [], "pause": None, "enabled": True}


async def test_tick_and_prepare_by_keyboard(queue):
    queue.forms = ON
    await open_queue(queue)
    page = queue.page
    await page.keyboard.press("p")  # Nothing is ticked: nothing happens.
    await settle_keys(page)
    assert queue.writes == []
    for key in "jxjxkx":  # tick 101, tick 102, untick 101
        await page.keyboard.press(key)
    await expect(page.get_by_role("button", name="Prepare (1)")).to_be_visible()
    # Review & Apply takes the ticked jobs.
    await expect(page.get_by_role("button", name="Review & Apply (1) →")).to_be_visible()
    await page.keyboard.press("p")
    await expect(page.get_by_role("button", name="Prepare (1)")).to_have_count(0)
    assert queue.writes == [("POST", "/api/prepare", {"match_ids": [102], "links": {}})]


async def test_linkedin_job_asks_for_the_link_before_prepare(queue):
    queue.forms = ON
    queue.matches[0]["job"]["url"] = "https://www.linkedin.com/jobs/view/1"
    await open_queue(queue)
    page = queue.page
    await page.get_by_role("checkbox", name="Pick Example role 101").check()
    field = page.get_by_label("Employer's application link")
    await expect(field).to_be_visible()
    await page.get_by_role("button", name="Prepare (1)").click()
    await expect(field).to_be_focused()
    assert queue.writes == []
    await field.fill("https://careers.example.invalid/1")
    queue.refuse = {"detail": "Another picked job has the same application link.",
                    "match_ids": [101], "needs_link": True}
    await page.get_by_role("button", name="Prepare (1)").click()
    # A refusal is shown at its job, as text, and the tick stays.
    await expect(page.locator("#job-101")).to_contain_text("has the same application link.")
    await expect(page.get_by_text("API error")).to_have_count(0)
    queue.refuse = None
    await page.get_by_role("button", name="Prepare (1)").click()
    await expect(page.get_by_role("button", name="Prepare (1)")).to_have_count(0)
    assert queue.writes[-1][2] == {
        "match_ids": [101], "links": {"101": "https://careers.example.invalid/1"}}


async def test_enter_in_an_answer_saves_only_the_answer(queue):
    question = {"id": 7, "question": "Notice period?", "options": [], "kind": "fact"}
    private = {"id": 8, "question": "I accept the terms", "options": [], "kind": "consent"}
    queue.forms = {**ON, "requests": [{
        "id": 1, "job_match_id": 900, "title": "Invented form", "company": "Example",
        "apply_url": "https://example.invalid/apply", "host": "example.invalid",
        "status": "needs_owner", "waiting_for": None, "reason": None, "model": None, "steps": 1,
        "seconds": 1, "requested_at": "2026-12-28T08:00:00", "started_at": None,
        "finished_at": None, "application_id": 3, "application_status": "awaiting_submission",
        "questions": [question, private], "answers": [],
    }]}
    await open_queue(queue)
    page = queue.page
    await page.get_by_role("button", name="Invented form").click()
    await expect(page.get_by_text("I accept the terms")).to_be_visible()
    await expect(page.get_by_label("I accept the terms")).to_have_count(0)
    await page.get_by_label("Notice period?", exact=True).fill("sax")
    await page.keyboard.press("Enter")
    await expect(page.get_by_text("This form does not get what you save here")).to_be_visible()
    await settle_keys(page)
    await expect(page.get_by_text("Reviewing 1 of")).to_have_count(0)
    # No class goes with it unless the owner chose one.
    assert [write for write in queue.writes if write[1].startswith("/api/answers")] == [
        ("POST", "/api/answers/open/7", {"value": "sax", "remember": True})]


async def test_without_a_form_model_the_page_says_so_and_stays_useful(queue):
    queue.forms = {**ON, "enabled": False}
    await open_queue(queue)
    page = queue.page
    await expect(page.get_by_role("link", name="Choose one in Settings")).to_have_attribute(
        "href", "/settings?tab=form-model")
    for key in "jxp":
        await page.keyboard.press(key)
    await settle_keys(page)
    assert queue.writes == []
    await page.keyboard.press("Enter")
    await expect(page.get_by_text("Reviewing 1 of 1")).to_be_visible()
