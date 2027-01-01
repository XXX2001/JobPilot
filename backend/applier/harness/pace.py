# pyright: strict, reportPrivateUsage=false
"""A person's pace for typing, the mouse, scrolling and reading.

This is pacing and nothing else: it does not hide that the browser is automated.
INPUT_PACE=0 removes every delay. The delays of one tab are bounded, so that a form
stays within FORM_WORK_SECONDS.
"""

from __future__ import annotations

import asyncio
import math
import random
import re
from weakref import WeakKeyDictionary

from playwright.async_api import Page

from backend.config import settings

BUDGET_SHARE = 0.4  # of FORM_WORK_SECONDS; the rest is for the page and the model
KEY_BY_KEY_CHARS = 120
LONG_TEXT_PIECES = 40
READ_CHARS_PER_SECOND = 90  # looking through a form, not studying it
READ_MOST_S = 4
SCROLL_PX = 220


class _Tab:
    def __init__(self):
        self.spent = 0.0
        self.mouse: tuple[float, float] | None = None
        self.read: set[str] = set()


_tabs: WeakKeyDictionary[Page, _Tab] = WeakKeyDictionary()


def _tab(page: Page) -> _Tab:
    return _tabs.setdefault(page, _Tab())


def spent(page: Page) -> float:
    """The seconds of pauses this tab has had so far, for the trace of a form."""
    return _tab(page).spent


def paced(page: Page) -> bool:
    return settings.INPUT_PACE > 0 and (
        _tab(page).spent < BUDGET_SHARE * settings.FORM_WORK_SECONDS)


async def _sleep(page: Page, seconds: float) -> None:
    if paced(page):
        seconds *= settings.INPUT_PACE
        _tab(page).spent += seconds
        await asyncio.sleep(seconds)


async def pause(page: Page, median: float) -> None:
    """A varied pause, between half and two and a half times the median."""
    varied = random.lognormvariate(0, 0.4) * median
    await _sleep(page, min(2.5 * median, max(0.5 * median, varied)))


async def read(page: Page, text: str):
    """Time to look at the words that were not on the screen before."""
    if not paced(page):
        return
    seen = _tab(page).read
    new = {line.strip() for line in text.splitlines()} - seen
    seen |= new
    await _sleep(page, min(READ_MOST_S, sum(map(len, new)) / READ_CHARS_PER_SECOND))


async def move_mouse(page: Page, x: float, y: float):
    """Move to a point in a few steps, slower at both ends."""
    if not paced(page):
        return
    tab = _tab(page)
    if tab.mouse is None:
        size = page.viewport_size or {"width": 1000, "height": 700}
        tab.mouse = size["width"] / 2, size["height"] / 2
    x0, y0 = tab.mouse
    steps = min(12, max(3, round(math.hypot(x - x0, y - y0) / 80)))
    for step in range(1, steps + 1):
        part = (1 - math.cos(math.pi * step / steps)) / 2
        await page.mouse.move(x0 + (x - x0) * part, y0 + (y - y0) * part)
        await pause(page, 0.018)
    tab.mouse = x, y
    await pause(page, 0.12)


def press_ms(page: Page) -> float:
    """How long the mouse button stays down."""
    return random.uniform(40, 110) * min(1, settings.INPUT_PACE) if paced(page) else 0


def pieces(page: Page, text: str) -> list[str]:
    """Single keys for a short text, groups of words for a long one.

    A line break is never a piece of its own: inserted alone, Chrome takes it for Enter,
    which sends the form of a one-line field.
    """
    body = text.rstrip()
    if not paced(page) or not body:
        return [text]
    if len(text) <= KEY_BY_KEY_CHARS:
        found = re.findall(r"[^\S ]*(?: |\S)", body)
    else:
        size, found = math.ceil(len(text) / LONG_TEXT_PIECES), [""]
        for word in re.findall(r"\s*\S+", body):
            if len(found[-1]) >= size:
                found.append("")
            found[-1] += word
    found[-1] += text[len(body):]
    return found


async def between_pieces(page: Page, piece: str) -> None:
    await pause(page, 0.07 if len(piece) == 1 else 0.2)


def scroll_parts(page: Page, delta: float) -> list[float]:
    parts = max(1, math.ceil(abs(delta) / SCROLL_PX)) if paced(page) else 1
    return [delta / parts] * parts
