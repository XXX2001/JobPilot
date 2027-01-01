# pyright: strict
"""Answer a reCAPTCHA v2 on an open page: tick the box, pick the tiles, verify, read the verdict."""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import Mapping, Sequence
from typing import cast

from playwright.async_api import Page

from backend.config import settings

from . import widget
from .decisions import Question, Reply, decide
from .tiles import Ask, Method, choose

logger = logging.getLogger(__name__)
_MAX_REPLACED = 6  # how often new pictures of one challenge are looked at


async def _first_challenge(page: Page) -> bool:
    """Whether a challenge came up after the tick; False when the widget is content or silent."""
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline and not await widget.solved(page):
        shown = await widget.look(page)
        if shown and shown["tiles"]:
            return True
        await asyncio.sleep(0.25)
    return False


async def _pick(page: Page, ask: Ask, pace: float) -> dict[int, str]:
    """Click the tiles with the object. The ones that get a new picture, with their old one."""
    shown, frame = await widget.drawn(page), widget.challenge(page)
    if shown is None or frame is None:
        return {}
    dim = 4 if len(shown["tiles"]) > 9 else 3
    grid = frame.locator(widget.GRID)
    # As the browser draws it: the picture is not fetched again, which returns a worse one.
    picture = await (grid if await grid.count() else frame.locator(widget.TABLE)).screenshot()
    # In a grid of 4x4 a tile is a part of one photo: a question about regions.
    method = settings.captcha_method_4x4 if dim == 4 else settings.captcha_method
    wanted = await choose(ask, picture, dim, shown["prompt"], cast(Method, method))
    replaced: dict[int, str] = {}
    for tile in wanted:
        now = await widget.look(page)
        if now is None or tile >= len(now["tiles"]) or now["tiles"][tile]["selected"]:
            continue  # A second click would take the choice back.
        if (box := await frame.locator(widget.TILE).nth(tile).bounding_box()) is None:
            continue
        await widget.click(page, box, pace)
        await widget.pause(180, 420, pace)
        after = await widget.look(page)
        if after and tile < len(after["tiles"]) and after["tiles"][tile]["dynamic"]:
            replaced[tile] = now["tiles"][tile]["src"]
            # The mark would read as a choice, which the next click on this tile takes back.
            await frame.locator(widget.TILE).nth(tile).evaluate(
                "e => { e.style.cssText = ''; e.className = 'rc-imageselect-tile'; }")
    return replaced


async def _new_pictures(page: Page, old: dict[int, str]) -> None:
    """Wait until every replaced tile shows another picture, at most eight seconds."""
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        shown = await widget.look(page)
        if shown and all(shown["tiles"][tile]["src"] not in ("", src)
                         for tile, src in old.items() if tile < len(shown["tiles"])):
            return
        await asyncio.sleep(0.25)


async def _verdict(page: Page, watch: widget.Watch, before: widget.Shown) -> widget.Verdict:
    """What the press achieved: the server first, then the checkbox, then the challenge."""
    deadline, refused = time.monotonic() + 15, 0.0
    while time.monotonic() < deadline:
        await watch.idle()
        if watch.accepted or watch.accepted is None and await widget.solved(page):
            return "solved"
        if watch.accepted is False:
            refused = refused or time.monotonic()
            if time.monotonic() - refused > 2:  # It may still ask for the new pictures.
                return "rejected"
        now = await widget.look(page)
        if now and (said := widget.verdict(before, now)) != "unknown":
            return said
        await asyncio.sleep(0.25)
    return "unknown"


async def _solve(page: Page, watch: widget.Watch, ask: Ask) -> str:
    pace = settings.captcha_solver_pace
    await widget.click_checkbox(page, pace)
    if not await _first_challenge(page):
        logger.info("reCAPTCHA: no challenge came up after the tick")
        return await widget.token(page, 5) if await widget.solved(page) else ""
    for turn in range(1, settings.captcha_max_rounds + 1):
        shown = await widget.drawn(page)
        if not shown or not shown["tiles"] or "try again later" in shown["text"].lower():
            logger.info("reCAPTCHA: no grid or too many tries, in round %d", turn)
            return ""
        dynamic = watch.kind == "dynamic" or len(shown["tiles"]) <= 9 and bool(
            re.search(r"none left|until there are none", shown["prompt"], re.I))
        replaced = await _pick(page, ask, pace)
        for _ in range(_MAX_REPLACED):
            if not (dynamic and replaced):
                break
            await _new_pictures(page, replaced)
            replaced = await _pick(page, ask, pace)
        before = await widget.look(page) or shown
        watch.accepted = None
        # "Next" and "Skip" of a series load a picture, "Verify" asks for the verdict.
        series = re.search(
            r"next|próxim|weiter|suivant|skip|pular|überspringen|ignorer", before["button"], re.I)
        if await widget.press(
                page, "verify", "payload|userverify" if series else "userverify", pace):
            said = await _verdict(page, watch, before)
            logger.info("reCAPTCHA: round %d of %d tiles: %s", turn, len(shown["tiles"]), said)
            match said:
                case "solved":
                    return await widget.token(page, 5)
                case "blocked":
                    return ""
                case "rejected" | "unknown":
                    await widget.pause(600, 1000, pace)
                    continue
                case "more images":
                    pass
        # The same grid again would repeat the miss: take a new challenge.
        if not await widget.press(page, "reload", "reload", pace):
            logger.info("reCAPTCHA: the widget did not answer in round %d", turn)
            return ""
        await widget.pause(600, 1000, pace)
    return ""


async def solve(page: Page) -> str:
    """The answer of the widget, or "" when the try failed. It never raises."""

    async def ask(images: Sequence[bytes], questions: Mapping[str, Question]) -> Reply:
        return await decide(
            settings.captcha_model_url, settings.captcha_model_name, images, questions,
            api_key=settings.captcha_model_api_key.get_secret_value(),
            timeout_s=settings.captcha_model_timeout_seconds)

    watch = widget.Watch(page)
    try:
        return await _solve(page, watch, ask)
    except Exception:  # noqa: BLE001 - the owner can still do it
        logger.warning("The automated try at a reCAPTCHA failed", exc_info=True)
        return ""
    finally:
        watch.stop()
