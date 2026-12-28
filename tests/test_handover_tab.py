"""The phone page on a real tab: local pages only, and a checkbox for a CAPTCHA."""

import asyncio
import inspect
from io import BytesIO
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
import uvicorn
from fastapi import FastAPI
from PIL import Image
from playwright.async_api import async_playwright

from backend.api import handover as routes
from backend.api.access import AccessBoundary
from backend.applier import handover
from backend.applier.harness import agent
from backend.applier.harness.form_model import Fact, ModelChain
from backend.browser import choices
from tests.test_harness_agent import ScriptedClient, step
from tests.test_harness_agent import run as decision_run
from tests.test_harness_facts import ScriptedModel

pytestmark = pytest.mark.asyncio(loop_scope="module")
PAGE = (Path(__file__).parent / "fixtures/harness/handover_captcha.html").as_uri()
BOX = {"x": 74, "y": 134}  # the middle of the checkbox
DECIDE = agent.decide  # the real one; the tests below forbid every other model call
OWNER_PRESS = [["mousedown", True], ["focusin", True], ["mouseup", True], ["click", True],
               ["input", True], ["change", True]]


@pytest_asyncio.fixture(scope="module")
async def browser():
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        yield browser
        await browser.close()


@pytest_asyncio.fixture(loop_scope="module")
async def tab(browser):
    page = await browser.new_page(viewport={"width": 1000, "height": 700})
    await page.route("https://**/*", lambda route: route.abort())
    await page.route("http://**/*", lambda route: route.abort())
    await page.goto(PAGE)
    yield page
    await page.close()


@pytest.fixture(autouse=True)
def phone_page_on(monkeypatch):
    choices.remember_phone_handover(True, "")
    monkeypatch.setattr(agent, "_POLL_SECONDS", 0.02)
    monkeypatch.setattr(agent, "HANDOFF_TIMEOUT_S", 0.5)
    monkeypatch.setattr(agent, "check_and_handle_captcha", AsyncMock(
        side_effect=AssertionError("no other CAPTCHA wait with a phone link")))
    for name in ("decide", "pick_slot", "classify_page"):
        monkeypatch.setattr(agent, name, AsyncMock(side_effect=AssertionError(name)))
    yield
    handover.end_all()
    handover._wrong.clear()
    choices.remember_phone_handover(False, "")


async def press(found, point=BOX):
    assert await found.input({"t": "down", **point})
    assert await found.input({"t": "up", **point})


async def until(check, seconds=5.0):
    async with asyncio.timeout(seconds):
        while True:
            value = check()
            if inspect.isawaitable(value):
                value = await value
            if value:
                return value
            await asyncio.sleep(0.02)


# ── Picture and input ─────────────────────────────────────────────────────────


async def test_the_picture_is_the_tab_and_a_press_lands_where_the_owner_pressed(tab):
    found = await handover.start(tab, "captcha")
    data = await found.frame()
    assert Image.open(BytesIO(data)).format == "JPEG"
    assert found.size == (1000.0, 700.0)
    await press(found)
    assert await tab.locator("#box").is_checked()
    # A press and a release: nothing is added, also no mouse movement.
    assert await tab.evaluate("log") == OWNER_PRESS
    assert found.sent == 2


async def test_text_keys_and_scrolling_reach_the_tab(tab):
    found = await handover.start(tab, "captcha")
    await found.frame()
    await press(found, {"x": 200, "y": 210})  # the Code field
    assert await found.input({"t": "text", "text": "x7Yz"})
    assert await tab.locator("#code").input_value() == "x7Yz"
    for down in (True, False):
        assert await found.input({"t": "key", "key": "Backspace", "down": down})
    assert await tab.locator("#code").input_value() == "x7Y"
    assert await found.input({"t": "wheel", "x": 500, "y": 400, "dx": 0, "dy": 300})
    assert await until(lambda: tab.evaluate("scrollY")) == 300
    assert all(trusted for _, trusted in await tab.evaluate("log"))


async def test_a_drag_is_each_move_of_the_owner_and_no_more(tab):
    found = await handover.start(tab, "captcha")
    await found.frame()
    await tab.evaluate("log.length = 0")
    assert await found.input({"t": "down", "x": 400, "y": 400})
    for x in (410, 430, 460):
        assert await found.input({"t": "move", "x": x, "y": 400, "held": True})
    assert await found.input({"t": "up", "x": 460, "y": 400})
    moves = [kind for kind, _ in await tab.evaluate("log") if kind == "mousemove"]
    assert len(moves) == 3 and found.sent == 5


async def test_no_download_and_no_file_chooser(tab, browser):
    page = '''<body style="margin:0">
        <a download="note.txt" href="data:text/plain,note"
           style="position:absolute;left:40px;top:260px">Download</a>
        <input type="file" id="cv" style="position:absolute;left:40px;top:300px">'''
    await tab.set_content(page)
    other = await browser.new_page()
    await other.set_content(page)
    found = await handover.start(tab, "captcha")
    await found.frame()
    choosers, downloads = [], []
    tab.on("download", lambda download: downloads.append(download))
    run = agent._Run(tab, "", {}, {"cv": Path(__file__)}, None, None, None, None, 60, None,
                     agent.AccountFlow(password=None, email="", company=""))
    run.phone = found
    tab.on("filechooser", lambda chooser: (choosers.append(chooser), run.filechooser(chooser)))
    await press(found, {"x": 60, "y": 270})  # the download link
    await press(found, {"x": 80, "y": 312})  # the file input
    await until(lambda: len(choosers) == 1 and len(downloads) == 1)
    # Cancelled, or deleted when the small file was complete before the cancel arrived.
    await until(lambda: not found.stopping)
    try:
        kept = None if await downloads[0].failure() == "canceled" else await downloads[0].path()
    except Exception:  # noqa: BLE001 - Playwright knows a deleted file no more
        kept = None
    assert kept is None or not Path(kept).exists()
    assert not run.choosers and await tab.locator("#cv").input_value() == ""

    # Only this tab, and only while the link works: other downloads are the owner's.
    async with other.expect_download() as elsewhere:
        await other.locator("a").click()
    assert await (await elsewhere.value).failure() is None
    found.finish()
    await until(lambda: found.session is None)
    async with tab.expect_download() as later:
        await tab.locator("a").click()
    assert await (await later.value).failure() is None
    await other.close()


async def test_a_link_that_ends_while_the_picture_is_taken_gives_no_picture(tab):
    found = await handover.start(tab, "captcha")
    taking = asyncio.create_task(found.frame())
    await asyncio.sleep(0)
    found.finish()
    assert await taking is None
    await until(lambda: found.session is None)
    assert await found.frame() is None and found.session is None


async def test_nothing_reaches_the_tab_after_the_end(tab):
    found = await handover.start(tab, "captcha")
    await found.frame()
    found.finish()
    assert not await found.input({"t": "down", **BOX})
    assert await found.frame() is None
    assert not await tab.locator("#box").is_checked() and found.sent == 0


async def test_a_closed_tab_ends_the_link(browser):
    page = await browser.new_page()
    await page.goto(PAGE)
    found = await handover.start(page, "captcha")
    await found.frame()
    await page.close()
    await until(lambda: not found.live)
    assert handover.claim(found.link.split("#")[1]) is None
    assert not await found.input({"t": "down", **BOX})


async def test_a_tab_that_goes_to_another_page_stays_the_one_tab(tab):
    found = await handover.start(tab, "captcha")
    await found.frame()
    await tab.goto(PAGE + "?next")
    assert found.live and await found.frame() is not None
    await press(found)
    assert await tab.locator("#box").is_checked()


# ── The form driver during a hand-over ────────────────────────────────────────


class Watch:
    """What the driver does: every model call, every read of the page, every action."""

    def __init__(self, monkeypatch, model):
        self.model, self.reads, self.actions = model, 0, 0
        observe = agent.observe

        async def counted(*args, **kwargs):
            self.reads += 1
            return await observe(*args, **kwargs)

        def counting(real):
            async def acted(*args, **kwargs):
                self.actions += 1
                return await real(*args, **kwargs)

            return acted

        monkeypatch.setattr(agent, "observe", counted)
        for name in ("act", "attach"):
            monkeypatch.setattr(agent, name, counting(getattr(agent, name)))

    @property
    def calls(self):
        return len(self.model.pages)


async def drive(tab, model, **kwargs):
    return await agent.run_harness(
        tab, goal="Fill for review", slots={}, documents={}, writer=None, client=None,
        job_id=None, chain=ModelChain([model], max_calls=40),
        facts=[Fact("name", "Full name", "Robin Example")],
        open_phone=lambda page, kind: handover.start(page, kind, request_id=3), **kwargs)


async def test_no_model_call_and_no_own_action_between_the_link_and_done(tab, monkeypatch):
    model = ScriptedModel([("WAIT", "captcha")])
    watch = Watch(monkeypatch, model)
    told = []

    async def notify(kind, message):
        told.append((kind, message, handover.of(tab)))

    run = asyncio.create_task(drive(tab, model, notify=notify))
    found = await until(lambda: told and told[0][2])
    assert told[0][0] == "captcha" and found.kind == "captcha" and found.request_id == 3
    assert found.link not in told[0][1]
    calls = watch.calls
    await tab.evaluate("log.length = 0; changes = 0")

    # The link exists and nobody has opened it: the page is only read.
    await asyncio.sleep(0.2)
    assert watch.calls == calls and watch.actions == 0
    assert await tab.evaluate("[log, changes]") == [[], 0]

    # The owner opens the page: from now on JobPilot does not even read the tab.
    found.attach()
    await asyncio.sleep(0.1)
    reads = watch.reads
    await asyncio.sleep(0.3)
    assert watch.reads == reads

    # The owner ticks the box. The page changes and the challenge is gone, which ends a
    # hand-over without a phone link; here JobPilot still waits for Done.
    await found.frame()
    await press(found)
    assert await tab.locator("#box").is_checked() and not await agent.captcha_open(tab)
    await asyncio.sleep(0.4)
    assert not run.done() and found.live
    assert watch.calls == calls and watch.reads == reads and watch.actions == 0
    assert await tab.evaluate("[log, changes]") == [OWNER_PRESS, 0]

    # Done: the link is dead, and JobPilot reads the page again and goes on.
    found.finish()
    result = await asyncio.wait_for(run, 10)
    assert result.report.ready and not result.waiting_for
    assert watch.calls > calls and watch.reads > reads
    assert handover.claim(found.link.split("#")[1]) is None
    assert not await found.input({"t": "down", **BOX})


async def test_a_step_done_from_the_phone_without_done_is_read_when_the_link_ends(
    tab, monkeypatch
):
    """The phone drops off the network after the tick: the form must not be lost."""
    monkeypatch.setattr(handover, "LIFETIME_S", 0.8)
    model = ScriptedModel([("WAIT", "captcha")])
    watch = Watch(monkeypatch, model)
    told = []

    async def notify(kind, message):
        told.append(handover.of(tab))

    run = asyncio.create_task(drive(tab, model, notify=notify, handoff_s=0.1))
    found = await until(lambda: told and told[0])
    found.attach()
    calls = watch.calls
    await found.frame()
    await press(found)
    await until(lambda: not found.live)
    assert watch.calls == calls and watch.actions == 0  # nothing until the link has ended
    result = await asyncio.wait_for(run, 10)
    assert result.report.ready and not result.waiting_for and not found.done.is_set()


@pytest.mark.parametrize("kind, link_kind", [("captcha", "captcha"), ("login_wall", "signin")])
async def test_no_model_call_without_a_form_model_and_for_a_sign_in(
    tab, monkeypatch, kind, link_kind
):
    """The older path asks a model whether the wait is over. With a link it must not."""
    monkeypatch.setattr(agent, "decide", DECIDE)
    client = ScriptedClient([step("DONE", page_kind=kind), step("DONE")])
    told = []

    async def notify(what, message):
        told.append(handover.of(tab))

    run = asyncio.create_task(decision_run(
        tab, client, notify=notify,
        open_phone=lambda page, what: handover.start(page, what, request_id=3)))
    found = await until(lambda: told and told[0])
    assert found.kind == link_kind
    asked = len(client.requests)
    await tab.evaluate("log.length = 0; changes = 0")
    await asyncio.sleep(0.2)  # the link exists, nobody has opened it
    found.attach()
    await found.frame()
    await press(found)
    await asyncio.sleep(0.3)
    assert not run.done() and len(client.requests) == asked
    assert await tab.evaluate("[log, changes]") == [OWNER_PRESS, 0]
    agent.classify_page.assert_not_awaited()
    agent.check_and_handle_captcha.assert_not_awaited()
    found.finish()
    try:
        await asyncio.wait_for(run, 10)
    except (agent.HarnessBlocked, agent.HarnessStuck):
        pass  # What the form does after Done is not this test's subject.
    assert len(client.requests) > asked


async def test_the_form_goes_on_when_the_owner_solves_it_at_the_computer(tab, monkeypatch):
    """Nobody opens the link: the wait ends as it did before, and the link ends with it."""
    model = ScriptedModel([("WAIT", "captcha")])
    watch = Watch(monkeypatch, model)
    links = []

    async def owner(kind, message):
        links.append(handover.of(tab))
        await tab.locator("#box").check()

    result = await asyncio.wait_for(drive(tab, model, notify=owner), 10)
    assert result.report.ready and watch.calls > 1
    assert links[0] is not None and not links[0].live and not links[0].opened


async def test_the_wait_lasts_as_long_as_the_link_and_ends_with_it(tab, monkeypatch):
    monkeypatch.setattr(handover, "LIFETIME_S", 1.2)
    model = ScriptedModel([("WAIT", "captcha")])
    links = []

    async def notify(kind, message):
        links.append(handover.of(tab))
        links[0].attach()

    started = asyncio.get_running_loop().time()
    with pytest.raises(agent.HarnessBlocked) as error:
        await drive(tab, model, notify=notify, handoff_s=0.1)
    waited = asyncio.get_running_loop().time() - started
    assert 1.0 < waited < 4 and error.value.result.waiting_for == "captcha"
    assert not links[0].live and len(model.pages) == 1


async def test_without_the_setting_there_is_no_link_and_the_wait_is_the_old_one(tab):
    choices.remember_phone_handover(False, "")
    model = ScriptedModel([("WAIT", "captcha")])
    links = []

    async def notify(kind, message):
        links.append(handover.of(tab))

    with pytest.raises(agent.HarnessBlocked):
        await drive(tab, model, notify=notify)
    assert links == [None]


async def test_a_press_that_waits_for_the_owner_gets_a_link_and_done_reads_the_step(
    tab, monkeypatch
):
    await tab.set_content('''<p>Step 1 of 2</p><form onsubmit="return false">
        <label>Full name<input value="Robin Example"></label>
        <button type=button style="position:absolute;left:40px;top:300px;width:120px;height:40px"
          onclick="document.body.innerHTML='<p>Step 2 of 2</p><label>Full name\
<input value=&quot;Robin Example&quot;></label><button>Send application</button>'">Weiter</button>
        </form>''')
    model = ScriptedModel([("CLICK", "Weiter", "none")])
    watch = Watch(monkeypatch, model)
    told = []

    async def notify(kind, message):
        told.append(handover.of(tab))

    run = asyncio.create_task(drive(tab, model, notify=notify))
    found = await until(lambda: told and told[0])
    assert found.kind == "press"
    found.attach()
    calls = watch.calls
    await found.frame()
    await press(found, {"x": 100, "y": 320})
    await until(lambda: tab.locator("text=Step 2 of 2").count())
    await asyncio.sleep(0.3)
    assert not run.done() and watch.calls == calls and watch.actions == 0
    found.finish()
    result = await asyncio.wait_for(run, 10)
    assert result.stop in {"ready", "submit_point", "needs_owner"} and watch.calls > calls


# ── The page itself, opened as a phone would ──────────────────────────────────


@pytest_asyncio.fixture(loop_scope="module")
async def served():
    """The phone routes behind the access boundary, on a loopback port of this test."""
    app = FastAPI()
    app.include_router(routes.phone)
    app.add_middleware(AccessBoundary, allowed_origins=[], extra_hosts=[], secret="unused")
    server = uvicorn.Server(uvicorn.Config(
        app, host="127.0.0.1", port=0, log_level="warning", lifespan="off"))
    task = asyncio.create_task(server.serve())
    await until(lambda: server.started)
    yield f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"
    server.should_exit = True
    await task


@pytest_asyncio.fixture(loop_scope="module")
async def phone(browser):
    context = await browser.new_context(
        viewport={"width": 390, "height": 780}, has_touch=True, is_mobile=True)
    yield await context.new_page()
    await context.close()


async def test_the_owner_ticks_the_box_from_the_phone_page_and_presses_done(
    tab, phone, served, monkeypatch
):
    monkeypatch.setattr(handover, "address", lambda: served)
    monkeypatch.setattr(routes, "FRAME_SECONDS", 0.05)
    found = await handover.start(tab, "captcha")
    link = found.link
    asked = []
    phone.on("request", lambda request: asked.append(request.url))
    sockets = []
    phone.on("websocket", lambda socket: sockets.append(socket.url))
    await phone.goto(link)
    picture = phone.locator("#tab")
    await picture.wait_for(state="visible")
    await until(lambda: found.size[0])

    # The secret part is gone from the address bar, the history and every request.
    token = link.split("#")[1]
    assert phone.url == f"{served}/handover" and await phone.evaluate("history.length") <= 2
    assert not any(token in url for url in asked + sockets)

    # One finger on the checkbox, at the scale of the phone.
    box = await picture.bounding_box()
    scale = box["width"] / found.size[0]
    await phone.touchscreen.tap(box["x"] + BOX["x"] * scale, box["y"] + BOX["y"] * scale)
    await until(lambda: tab.locator("#box").is_checked())
    assert await tab.evaluate("log") == OWNER_PRESS

    # Text for the field the owner tapped.
    await phone.touchscreen.tap(box["x"] + 200 * scale, box["y"] + 210 * scale)
    await phone.locator("#text").fill("x7Yz")
    await phone.locator("#typing button[type=submit]").click()
    await until(lambda: tab.locator("#code").input_value())
    assert await tab.locator("#code").input_value() == "x7Yz"

    await phone.locator("#done").click()
    await until(lambda: found.done.is_set())
    await phone.locator("text=Done. JobPilot goes on").wait_for()
    assert not found.live

    # The same link again, also after a reload: it opens nothing.
    await phone.goto(link)
    await phone.locator("text=This link does not work any more").wait_for()
    assert await phone.evaluate("sessionStorage.length") == 0
    await phone.reload()
    await phone.locator("text=This link does not work any more").wait_for()


async def test_a_second_page_takes_the_tab_over_and_the_first_one_stops(
    tab, phone, browser, served, monkeypatch
):
    monkeypatch.setattr(handover, "address", lambda: served)
    monkeypatch.setattr(routes, "FRAME_SECONDS", 0.05)
    found = await handover.start(tab, "captcha")
    await phone.goto(found.link)
    await phone.locator("#tab").wait_for(state="visible")
    other = await browser.new_page()
    await other.goto(found.link)
    await other.locator("#tab").wait_for(state="visible")
    await phone.locator("text=The tab is now shown on another page").wait_for()
    assert found.live
    await other.close()
