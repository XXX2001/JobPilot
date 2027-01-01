# pyright: strict
"""The reCAPTCHA v2 widget on a page: what it shows, what its server says, and how to press it."""

from __future__ import annotations

import asyncio
import json
import random
import re
import time
from contextlib import suppress
from typing import Literal, TypedDict, cast

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import FloatRect, Frame, Page, Response

ANCHOR_FRAME = 'iframe[title="reCAPTCHA"]'
GRID = "#rc-imageselect-target"
TABLE = 'table[class*="rc-imageselect-table"]'
TILE = "td.rc-imageselect-tile"
BUTTONS = {"verify": "#recaptcha-verify-button", "reload": "#recaptcha-reload-button"}
_ENDPOINT = re.compile(r"/recaptcha/(?:api2|enterprise)/(reload|userverify)(?:\?|$)")
# "Please try again." ends with a point: "Please try again later." is no rejection.
_REJECTED = re.compile(
    r"please try again\s*\.|select all matching images|select around the object", re.I)
_MORE_IMAGES = re.compile(r"also check the new images", re.I)


class Tile(TypedDict):
    src: str
    selected: bool
    dynamic: bool  # the widget puts a new picture in its place
    ready: bool  # its picture is drawn in full


class Shown(TypedDict):
    """What the challenge shows at one moment."""

    prompt: str
    image: str  # the address of the picture, "" without one
    tiles: list[Tile]
    button: str
    errors: list[str]
    text: str


_READ = r"""([grid, tile, button]) => {
    const clean = text => (text || '').replace(/\s+/g, ' ').trim();
    const errors = ['incorrect-response', 'error-select-more', 'error-dynamic-more',
        'error-select-something', 'error-message'].map(n => '.rc-imageselect-' + n).join();
    const source = e => {
        const img = e.querySelector('img'), at = img && img.getAttribute('src');
        const box = e.querySelector('.rc-image-tile-wrapper') || e;
        const back = /url\((['"]?)(.*?)\1\)/.exec(getComputedStyle(box).backgroundImage || '');
        return {src: at || (back ? back[2] : ''),
            ready: Number(getComputedStyle(box).opacity) >= .99
                && (at ? img.complete && img.naturalWidth > 0 : !!back)};
    };
    const tiles = document.querySelector(grid) ? [...document.querySelectorAll(tile)] : [];
    const image = document.querySelector('img.rc-imageselect-image');
    return {
        prompt: clean(document.querySelector('.rc-imageselect-instructions')?.innerText),
        image: image ? image.getAttribute('src') || '' : tiles.length ? source(tiles[0]).src : '',
        tiles: tiles.map(e => ({...source(e),
            selected: /selected/.test(e.className + ' ' +
                (e.querySelector('.rc-image-tile-wrapper')?.className || '')),
            dynamic: e.className.includes('rc-imageselect-dynamic-selected')})),
        button: clean(document.querySelector(button)?.innerText),
        errors: [...document.querySelectorAll(errors)].filter(e =>
            getComputedStyle(e).display !== 'none' && e.getBoundingClientRect().width > 0)
            .map(e => clean(e.innerText)),
        text: clean(document.body?.innerText).slice(0, 400),
    };
}"""


def challenge(page: Page) -> Frame | None:
    return next((frame for frame in page.frames
                 if "/recaptcha/api2/bframe" in frame.url and not frame.is_detached()), None)


async def look(page: Page) -> Shown | None:
    """The open challenge, or None when there is none or it is being replaced."""
    if (frame := challenge(page)) is None:
        return None
    with suppress(PlaywrightError):
        return cast(Shown, await frame.evaluate(
            _READ, [f"{GRID}, {TABLE}", TILE, BUTTONS["verify"]]))
    return None


async def solved(page: Page) -> bool:
    with suppress(PlaywrightError):
        anchor = page.frame_locator(ANCHOR_FRAME).first.locator("#recaptcha-anchor")
        return await anchor.count() > 0 and await anchor.get_attribute("aria-checked") == "true"
    return False


async def token(page: Page, wait_s: float) -> str:
    """The answer of the widget. It is written a moment after the response that carries it."""
    deadline = time.monotonic() + wait_s
    while True:
        for frame in page.frames:
            with suppress(PlaywrightError):
                if value := cast(str, await frame.evaluate(
                        """() => document.querySelector('textarea[name="g-recaptcha-response"]')
                            ?.value || ''""")):
                    return value
        if time.monotonic() >= deadline:
            return ""
        await asyncio.sleep(0.25)


async def drawn(page: Page, wait_s: float = 4) -> Shown | None:
    """The challenge once every tile is drawn in full, or as it is when the wait is over."""
    deadline = time.monotonic() + wait_s
    while True:
        shown = await look(page)
        if time.monotonic() >= deadline or shown and shown["tiles"] and all(
                tile["ready"] for tile in shown["tiles"]):
            return shown
        await asyncio.sleep(0.15)


# ── The mouse ────────────────────────────────────────────────────────────────


async def pause(low_ms: float, high_ms: float, pace: float = 1) -> None:
    await asyncio.sleep(random.uniform(low_ms, high_ms) * pace / 1000)


async def click(page: Page, box: FloatRect, pace: float) -> None:
    """Move past the box, then onto it, and click beside its middle."""
    x = box["x"] + box["width"] * random.uniform(0.35, 0.65)
    y = box["y"] + box["height"] * random.uniform(0.35, 0.65)
    await page.mouse.move(
        x + random.uniform(-40, 40), y + random.uniform(-20, 20), steps=random.randint(5, 8))
    await pause(40, 120, pace)
    await page.mouse.move(x, y, steps=random.randint(8, 13))
    await pause(60, 180, pace)
    # A bar of the page that lies over the widget can hold the button that sends the form.
    if not await page.evaluate("""([x, y]) => {
            const e = document.elementFromPoint(x, y);
            return !!e && e.tagName === 'IFRAME' && /recaptcha/i.test(e.src + ' ' + e.title);
        }""", [x, y]):
        raise RuntimeError("something else lies over the widget")
    await page.mouse.click(x, y)


async def click_checkbox(page: Page, pace: float) -> None:
    await page.locator(ANCHOR_FRAME).first.evaluate(
        "e => e.scrollIntoView({block: 'center', behavior: 'instant'})")
    box = await page.frame_locator(ANCHOR_FRAME).first.locator("#recaptcha-anchor").bounding_box()
    if box is None:
        raise RuntimeError("the checkbox is not drawn")
    await click(page, box, pace)


async def press(page: Page, button: Literal["verify", "reload"], answer: str, pace: float) -> bool:
    """Press a button of the challenge; False when the widget asked its server nothing.

    *answer*: the endpoint that answers the press. Without one the press did not register, and
    the click is sent to the button itself.
    """
    url = re.compile(rf"/recaptcha/(?:api2|enterprise)/(?:{answer})")
    for by_mouse in (True, False):
        if (frame := challenge(page)) is None:
            return False
        with suppress(PlaywrightError, RuntimeError):
            async with page.expect_response(url, timeout=2_500):
                place = frame.locator(BUTTONS[button])
                if by_mouse and (box := await place.bounding_box()):
                    await click(page, box, pace)
                elif not by_mouse:
                    await place.evaluate("e => e.click()")
            return True
    return False


# ── What its server says ─────────────────────────────────────────────────────


def parse(kind: str, body: str) -> tuple[bool | None, str]:
    """Whether the server took the answer, and the kind of the next challenge.

    The body is a list: ["uvresp", answer, 0 or 1, ..., the next challenge] after a press of
    "verify", ["rresp", ..., kind] for a challenge. Its strings are never kept or logged.
    """
    prefix, verdict, kind_of_next = r"^\)\]\}'\s*", None, ""
    with suppress(ValueError, TypeError, LookupError):
        after = said = json.loads(re.sub(prefix, "", body))
        if kind == "userverify":
            verdict = said[2] if said[0] == "uvresp" else None
            after = said[7] if said[0] == "uvresp" else ""  # a list, or the text of one
            after = json.loads(re.sub(prefix, "", after)) if isinstance(after, str) else after
        kind_of_next = after[5] if after[0] == "rresp" else ""
    return (
        bool(verdict) if type(verdict) is int and verdict in (0, 1) else None,
        kind_of_next if isinstance(kind_of_next, str) else "")


class Watch:
    """Listens to the widget's own requests. The page belongs to the caller: call `stop`."""

    def __init__(self, page: Page) -> None:
        self._page = page
        self.accepted: bool | None = None  # of the latest press; emptied before each
        self.kind = ""  # of the latest challenge
        self._reading: set[asyncio.Task[None]] = set()
        page.on("response", self._heard)

    def _heard(self, response: Response) -> None:
        if found := _ENDPOINT.search(response.url):
            self._reading.add(asyncio.ensure_future(self._read(found[1], response)))

    async def _read(self, kind: str, response: Response) -> None:
        with suppress(PlaywrightError):
            accepted, of_next = parse(kind, (await response.body()).decode(errors="replace"))
            if kind == "userverify":
                self.accepted = accepted
            self.kind = of_next or self.kind

    async def idle(self) -> None:
        """Wait until every response heard so far is read."""
        while self._reading:
            reading = set(self._reading)
            await asyncio.gather(*reading, return_exceptions=True)
            # Removed here: gather returns at once for tasks that have finished, so a callback
            # of theirs would never run and this loop would hold the whole app (2027-01-01).
            self._reading -= reading

    def stop(self) -> None:
        self._page.remove_listener("response", self._heard)


type Verdict = Literal["solved", "rejected", "more images", "blocked", "unknown"]


def verdict(before: Shown, now: Shown) -> Verdict:
    """What the challenge says about the last press, when its server said nothing clear."""
    if "try again later" in now["text"].lower():
        return "blocked"
    if any(_REJECTED.search(error) for error in now["errors"]):
        return "rejected"
    if any(_MORE_IMAGES.search(error) for error in now["errors"]):
        same = before["image"] and (before["prompt"], before["image"]) == (
            now["prompt"], now["image"])
        return "more images" if same else "rejected"
    return "unknown"
