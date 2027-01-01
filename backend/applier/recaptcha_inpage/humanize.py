"""Humanised mouse input (Python port of the pointer parts of Captain's
``core/humanize.ts``).

A two-stage overshoot-and-settle move, a pause, then a click off-centre inside
the 0.35–0.65 band of a box. All of it runs on ``page.mouse`` in the top-level
page's CSS-pixel coordinate space, which is also the space
``locator.bounding_box()`` reports — so a tile box measured inside the
challenge iframe is clicked at the right place regardless of the device scale
factor.

Limits (same caveat as the TS): the timings are randomised, not calibrated
against a real human; they slow a run down, they do not make it undetectable.
The drawn-cursor overlay and the slider-drag helpers from the TS are **not**
ported: the cursor is a diagnostic that writes to the live page, and the drags
are for slider widgets, not reCAPTCHA v2 image grids.
"""

from __future__ import annotations

import asyncio
import random
from typing import Any, TypedDict

# Captain config defaults (CAPTAIN_OVERSHOOT_X / _Y). The first move lands this
# far, at most, off the target before settling onto it.
OVERSHOOT_X = 80.0
OVERSHOOT_Y = 40.0


class Box2D(TypedDict):
    x: float
    y: float
    width: float
    height: float


async def random_delay(min_ms: float, max_ms: float) -> None:
    ms = min_ms + random.random() * (max_ms - min_ms)
    await asyncio.sleep(ms / 1000.0)


def random_point_in_box(box: Box2D | dict[str, float]) -> dict[str, float]:
    """A point inside the middle band of the box, never dead centre (Captain's
    ``randomPointInBox``: the 0.35–0.65 fraction on each axis)."""
    return {
        "x": box["x"] + box["width"] * (0.35 + random.random() * 0.30),
        "y": box["y"] + box["height"] * (0.35 + random.random() * 0.30),
    }


async def move_mouse_human(page: Any, target_x: float, target_y: float, pace: float = 1.0) -> None:
    """Approach in two stages: an overshoot near the target, a pause, then the
    settle onto it (Captain's ``moveMouseHuman``)."""
    pre_x = target_x + (random.random() - 0.5) * OVERSHOOT_X
    pre_y = target_y + (random.random() - 0.5) * OVERSHOOT_Y
    await page.mouse.move(pre_x, pre_y, steps=5 + random.randint(0, 3))
    await random_delay(40 * pace, 120 * pace)
    await page.mouse.move(target_x, target_y, steps=8 + random.randint(0, 5))


async def _over_widget(page: Any, point: dict[str, float]) -> bool:
    """Whether a click at this point reaches the widget's own frame. A bar of the page that
    lies over it can hold the button that sends the form."""
    return await page.evaluate("""({x, y}) => {
        const e = document.elementFromPoint(x, y);
        return !!e && e.tagName === 'IFRAME' && /recaptcha/i.test(e.src + ' ' + e.title);
    }""", point)


async def human_click_box(
    page: Any, box: Box2D | dict[str, float], pace: float = 1.0
) -> dict[str, float]:
    """Move to an off-centre point of ``box`` and click it (Captain's
    ``humanClickBox``). Returns the clicked point for the record."""
    point = random_point_in_box(box)
    await move_mouse_human(page, point["x"], point["y"], pace)
    await random_delay(60 * pace, 180 * pace)
    if not await _over_widget(page, point):
        raise RuntimeError("something else lies over the widget")
    await page.mouse.click(point["x"], point["y"])
    return point
