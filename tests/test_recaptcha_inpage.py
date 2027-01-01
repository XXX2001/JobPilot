"""The automated try at a reCAPTCHA v2: the model, the choice of tiles, and a widget of our own."""

import asyncio
import base64
import io
import json
import signal
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from PIL import Image
from playwright.async_api import async_playwright

from backend.applier import captcha_handler
from backend.applier.recaptcha_inpage import decisions, solver, tiles, widget
from backend.config import settings

MODEL = "http://localhost:8009/"


def picture(width=300, height=300):
    """A red picture with a white square in its top left corner."""
    image = Image.new("RGB", (width, height), "red")
    image.paste("white", (0, 0, width // 3, height // 3))
    out = io.BytesIO()
    image.save(out, format="PNG")
    return out.getvalue()


def server(*replies):
    """A model server that gives *replies* one after another, and what it was asked."""
    asked, left = [], list(replies)

    def handle(request):
        asked.append(request)
        reply = left.pop(0) if len(left) > 1 else left[0]
        if isinstance(reply, Exception):
            raise reply
        return reply

    return asked, lambda **kwargs: httpx.AsyncClient(
        transport=httpx.MockTransport(handle), **kwargs)


def answers(**values):
    return httpx.Response(200, json={"answers": values})


# ── The model ────────────────────────────────────────────────────────────────


async def test_one_request_carries_the_images_the_questions_and_the_key():
    asked, client = server(answers(
        a={"noul": 0.9}, b={"type": "refusal"}, c={"box": {"top": 0, "bottom": 1, "left": 0,
                                                          "right": 0.5}, "confidence": 0}))
    question = {"type": "noul", "instructions": "A bus?"}
    reply = await decisions.decide(
        MODEL, "d1-2B", [picture(90, 60)], {"a": question}, api_key="key", client=client)
    (request,), body = asked, json.loads(asked[0].content)
    assert str(request.url) == "http://localhost:8009/api/v1/decisions"
    assert request.headers["authorization"] == "Bearer key"
    assert body["model"] == "d1-2B" and body["questions"] == {"a": question}
    sent = body["state"][0]["image_url"]["url"].removeprefix("data:image/png;base64,")
    # A small picture is scaled up to the size on which the model was measured.
    assert Image.open(io.BytesIO(base64.b64decode(sent))).size == (450, 300)
    assert reply["answers"] == {"a": {"noul": 0.9}, "c": {"boxes": [
        {"top": 0, "bottom": 1, "left": 0, "right": 0.5}]}}


@pytest.mark.parametrize("first, tries", [
    (httpx.Response(500), 2), (httpx.Response(429), 2), (httpx.ReadTimeout("slow"), 2),
    (httpx.Response(200, text="<html>"), 2),
    (httpx.Response(400), 1), (answers(a={"nothing": 1}), 1), (answers(a={"noul": True}), 1),
])
async def test_only_a_fault_that_can_pass_is_tried_again(first, tries):
    asked, client = server(first, answers(a={"noul": 1}))
    ask = decisions.decide(MODEL, "m", [], {}, client=client, backoff_s=0)
    if tries == 1:
        with pytest.raises(decisions.DecisionError):
            await ask
    else:
        assert (await ask)["answers"] == {"a": {"noul": 1}}
    assert len(asked) == tries


async def test_a_server_that_is_off_is_not_reachable():
    _, off = server(httpx.ConnectError("refused"))
    _, on = server(httpx.Response(404))
    assert not await decisions.model_reachable(MODEL, client=off)
    assert await decisions.model_reachable(MODEL, client=on)
    assert not await decisions.model_reachable("")


# ── The tiles ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("prompt, thing", [
    ("Select all images with traffic lights", "traffic light"),
    ("Select all squares containing crosswalks. If there are none, click skip", "crosswalk"),
    ("Select all images with buses Click verify once there are none left.", "bus"),
    ("Select all images with stairs", "stairs"), ("Select all images with a boat.", "boat"),
    ("Click verify once there are none left", "the requested object"),
])
def test_the_prompt_names_one_object(prompt, thing):
    assert tiles.category(prompt) == thing


def test_regions_cover_tiles():
    half = {"top": 0.0, "bottom": 0.25, "left": 0.0, "right": 0.5}
    assert tiles.coverage([half], 2) == [0.5, 0, 0, 0]
    assert tiles.coverage([half], 2, pad=0.1)[:2] == [pytest.approx(0.6), pytest.approx(0.06)]
    assert tiles.coverage([], 3) == [0] * 9


@pytest.mark.parametrize("method, requests", [
    ("perTile", 9), ("positional", 2), ("ensemble", 2), ("boxes", 1)])
async def test_every_method_finds_the_white_tile(method, requests):
    """The whole picture leaves the first tile open; the tile alone is clear."""
    asked = []

    async def ask(images, questions):
        asked.append(questions)
        if "boxes" in questions:
            return {"answers": {"boxes": {"boxes": [
                {"top": 0, "bottom": 0.3, "left": 0, "right": 0.3}]}}}
        if "hit" in questions:
            corner = Image.open(io.BytesIO(images[0])).convert("RGB").getpixel((5, 5))
            return {"answers": {"hit": {"noul": 0.9 if corner == (255, 255, 255) else 0.1}}}
        said = {name: {"noul": 0.1 if name.startswith("yes") else 0.9} for name in questions}
        return {"answers": said | {"yes0": {"noul": 0.5}, "no0": {"noul": 0.5}}}

    assert await tiles.choose(ask, picture(), 3, "Select all images with cars", method) == [0]
    assert len(asked) == requests


# ── The widget ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize("kind, body, said", [
    ("userverify", ["uvresp", "x", 1], (True, "")), ("userverify", ["uvresp", "x", 0], (False, "")),
    ("userverify", ["uvresp", "x", True], (None, "")), ("userverify", "no list", (None, "")),
    ("userverify", ["uvresp", "x", 0, 0, 0, 0, 0, json.dumps(["rresp", 0, 0, 0, [], "dynamic"])],
     (False, "dynamic")),
    ("userverify", ["uvresp", "x", 0, 0, 0, 0, 0, ["rresp", 0, 0, 0, [], "dynamic"]],
     (False, "dynamic")),
    ("userverify", ["uvresp", "x", 0, 0, 0, 0, 0, ""], (False, "")),
    ("reload", ["rresp", "x", None, 120, ["pmeta"], "dynamic"], (None, "dynamic")),
    ("reload", [], (None, "")),
])
def test_what_the_server_of_the_widget_says(kind, body, said):
    assert widget.parse(kind, ")]}'\n" + json.dumps(body)) == said


def shown(prompt="Select all buses", image="a", errors=(), text=""):
    return dict(prompt=prompt, image=image, tiles=[], button="", errors=list(errors), text=text)


@pytest.mark.parametrize("now, verdict", [
    (shown(errors=["Please try again."]), "rejected"),
    (shown(text="Please try again later."), "blocked"),
    (shown(errors=["Please also check the new images."]), "more images"),
    (shown(errors=["Please also check the new images."], image="b"), "rejected"),
    (shown(image="b"), "unknown"),
])
def test_what_the_challenge_says_after_a_press(now, verdict):
    assert widget.verdict(shown(), now) == verdict


@pytest.fixture
async def page():
    async with async_playwright() as pw:
        browser = await pw.chromium.launch()
        yield await browser.new_page()
        await browser.close()


@pytest.mark.parametrize("covered", [False, True])
async def test_a_click_lands_on_the_widget_or_is_not_made(page, covered):
    bar = "<button style='position:fixed;inset:0' onclick='window.hit=1'>Send</button>"
    await page.set_content("<iframe title=reCAPTCHA width=300 height=78 srcdoc='x'></iframe>"
                           + (bar if covered else ""))
    box = await page.locator("iframe").bounding_box()
    try:
        await widget.click(page, box, 0.01)
    except RuntimeError:
        assert covered
    else:
        assert not covered
    assert await page.evaluate("window.hit") is None


ANCHOR = """<div id=recaptcha-anchor role=checkbox aria-checked=false style="width:30px;height:30px"
    onclick="parent.postMessage('open','*')"></div><script>addEventListener('message', e => {
        document.querySelector('#recaptcha-anchor').setAttribute('aria-checked', 'true') })</script>"""
CHALLENGE = """<div class=rc-imageselect-instructions>Select all images with cars</div>
    <div id=rc-imageselect-target style="display:inline-block"><table cellspacing=0
    cellpadding=0>ROWS</table></div>
    <button id=recaptcha-verify-button>Verify</button><button id=recaptcha-reload-button></button>
    <script>
    document.querySelectorAll('td').forEach(e => e.onclick = () =>
        e.classList.toggle('rc-imageselect-tileselected'));
    document.querySelector('#recaptcha-verify-button').onclick = async () => {
        const right = [...document.querySelectorAll('td')].map(e => +/selected/.test(e.className));
        const reply = await fetch('/recaptcha/api2/userverify', {method: 'POST',
            body: right.join('')});
        if (JSON.parse((await reply.text()).slice(5))[2]) parent.postMessage('done', '*');
    }</script>""".replace("ROWS", "".join("<tr>" + "".join(
        "<td class=rc-imageselect-tile style='width:80px;height:80px'><img width=80 height=80 style='display:block' "
        f"src='/tile/{'white' if (r, c) == (0, 0) else 'red'}.png'></td>" for c in range(3))
        + "</tr>" for r in range(3)))
HOST = """<div class=g-recaptcha><iframe title=reCAPTCHA src="/recaptcha/api2/anchor" width=300
    height=78></iframe><textarea name=g-recaptcha-response></textarea></div><div id=c></div>
    <script>addEventListener('message', e => {
        if (e.data === 'open') c.innerHTML = '<iframe title="recaptcha challenge" width=400 '
            + 'height=420 src="/recaptcha/api2/bframe"></iframe>';
        else { document.querySelector('textarea').value = 'the answer'; c.innerHTML = '';
            document.querySelector('iframe').contentWindow.postMessage('done', '*'); } })</script>"""


@pytest.mark.parametrize("sees, answer", [(True, "the answer"), (False, "")])
async def test_a_widget_is_solved_on_the_page(page, monkeypatch, sees, answer):
    """Tick, pick the one white tile, verify. A model that sees nothing ends without an answer."""
    sent = []

    async def serve(route):
        path = route.request.url.removeprefix("https://site.test")
        if path.startswith("/tile/"):
            color = path[6:-4]
            out = io.BytesIO()
            Image.new("RGB", (80, 80), color).save(out, format="PNG")
            return await route.fulfill(body=out.getvalue(), content_type="image/png")
        if path.endswith("userverify"):
            sent.append(route.request.post_data)
            return await route.fulfill(
                body=")]}'\n" + json.dumps(["uvresp", "x", int(sent[-1] == "100000000")]))
        body = {"/": HOST, "/recaptcha/api2/anchor": ANCHOR, "/recaptcha/api2/bframe": CHALLENGE}
        await route.fulfill(body=body.get(path, ""), content_type="text/html")

    async def decide(url, model, images, questions, **_):
        corner = Image.open(io.BytesIO(images[0])).convert("RGB").getpixel((40, 40))
        return {"answers": {"hit": {"noul": float(sees and corner == (255, 255, 255))}}}

    monkeypatch.setattr(solver, "decide", decide)
    monkeypatch.setattr(captcha_handler, "model_reachable", AsyncMock(return_value=True))
    monkeypatch.setattr("backend.api.ws.manager.broadcast", told := AsyncMock())
    monkeypatch.setattr(settings, "captcha_model_url", MODEL)
    monkeypatch.setattr(settings, "captcha_solver_enabled", True)
    monkeypatch.setattr(settings, "captcha_max_rounds", 1)
    await page.route("**/*", serve)
    await page.goto("https://site.test/")
    assert await captcha_handler.try_solver(page, 7) == answer
    assert sent and told.await_count == sees


async def test_waiting_for_a_finished_reading_ends():
    """Seen live 2027-01-01: the wait never ended and held the event loop, time limit included."""
    watch = widget.Watch(MagicMock())
    done = asyncio.ensure_future(asyncio.sleep(0))
    await done
    watch._reading.add(done)
    signal.signal(signal.SIGALRM, lambda *_: (_ for _ in ()).throw(AssertionError("no end")))
    signal.alarm(3)
    try:
        await watch.idle()
    finally:
        signal.alarm(0)
    assert not watch._reading
