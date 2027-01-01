# pyright: strict
"""Which tiles of a challenge hold the object that it asks for."""

from __future__ import annotations

import asyncio
import io
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Literal, assert_never

from PIL import Image

from backend.config import settings

from .decisions import Box, Question, Reply

type Method = Literal["perTile", "positional", "ensemble", "boxes"]
type Ask = Callable[[Sequence[bytes], Mapping[str, Question]], Awaitable[Reply]]

#: The plurals that do not lose their "s" alone. Every other word keeps its form.
_SINGULAR = {"buses": "bus", "school buses": "school bus", "stairs": "stairs", "taxis": "taxi"}
_KNOWN = re.compile(
    r"(?:traffic light|bicycle|motorcycle|car|bridge|boat|mountain|palm tree|chimney|fire hydrant|"
    r"parking meter|tractor|truck|train|stop sign|fire truck|ambulance|crosswalk)s", re.I)
# What the widget says around the name of the object.
_AROUND = re.compile(
    r"^select\s+all\s+(?:images|squares)(?:\s+or\s+(?:images|squares))?"
    r"(?:\s+(?:that\s+)?(?:with|containing|contain|have|having|showing|show|of)\s+|\s*\.?$)"
    r"|\s*[-\u2013\u2014]?\s*if\s+there\s+are\s+none,?\s*click\s+skip\.?$"
    r"|\s*[-\u2013\u2014]?\s*click\s+verify(?:\s+once\s+there\s+are\s+none\s+left)?\.?$", re.I)


def category(prompt: str) -> str:
    """ "Select all images with traffic lights" asks for a "traffic light"."""
    said = _AROUND.sub("", prompt.strip())
    said = re.sub(r"^(?:the|a|an)\s+", "", re.sub(r"[.!?,;:]+\s*$", "", said).strip(), flags=re.I)
    known = said[:-1] if _KNOWN.fullmatch(said) else said
    return _SINGULAR.get(said.lower(), known) or "the requested object"


def crop_tiles(image: bytes, dim: int) -> list[bytes]:
    """The ``dim * dim`` tiles of the picture of a grid, row by row."""
    grid = Image.open(io.BytesIO(image))
    width, height = grid.size
    tiles: list[bytes] = []
    for tile in range(dim * dim):
        row, col = divmod(tile, dim)
        out = io.BytesIO()
        grid.crop((
            round(col * width / dim), round(row * height / dim),
            round((col + 1) * width / dim), round((row + 1) * height / dim),
        )).save(out, format="PNG")
        tiles.append(out.getvalue())
    return tiles


def coverage(boxes: Sequence[Box], dim: int, pad: float = 0.0) -> list[float]:
    """The largest share of each tile that one region covers.

    *pad*: each region grows by this share of a tile, because the model draws it around the
    middle of an object and misses the tiles at its edge.
    """
    def share(tile: int, box: Box) -> float:
        row, col = divmod(tile, dim)
        down = min(row + 1, max(box["top"], box["bottom"]) * dim + pad) - max(
            row, min(box["top"], box["bottom"]) * dim - pad)
        across = min(col + 1, max(box["left"], box["right"]) * dim + pad) - max(
            col, min(box["left"], box["right"]) * dim - pad)
        return max(0.0, down) * max(0.0, across)

    return [max((share(tile, box) for box in boxes), default=0.0) for tile in range(dim * dim)]


async def choose(ask: Ask, image: bytes, dim: int, prompt: str, method: Method) -> list[int]:
    """The tiles to click, counted row by row from 0. A tile without an answer is not clicked."""
    thing, count = category(prompt), dim * dim
    if method == "boxes":
        answers = (await ask([image], {"boxes": {
            "type": "box",
            "instructions": f"The full extent of every {thing} in this image, from edge to edge.",
        }}))["answers"]
        covered = coverage(
            answers.get("boxes", {}).get("boxes", []), dim, settings.captcha_box_pad)
        return [t for t in range(count) if covered[t] >= settings.captcha_min_overlap]

    crops, free = crop_tiles(image, dim), asyncio.Semaphore(settings.captcha_per_tile_concurrency)

    async def alone(tile: int) -> float:
        async with free:
            answers = (await ask([crops[tile]], {"hit": {
                "type": "noul", "instructions": f"Does this image contain a {thing}?",
                "criteria": {"true": f"A {thing} is visible, even if only part of it",
                             "false": f"No {thing} is visible"}}}))["answers"]
        return answers.get("hit", {}).get("noul", 0.0)

    match method:
        case "perTile":
            likely = await asyncio.gather(*(alone(tile) for tile in range(count)))
            return [t for t in range(count) if likely[t] >= settings.captcha_tile_threshold]
        case "positional" | "ensemble":
            likely = await _in_the_grid(ask, image, dim, thing, both=method == "ensemble")
        case _:
            assert_never(method)
    # A tile that the whole picture leaves open is asked about alone, and that answer decides.
    low, high = settings.captcha_band_low, settings.captcha_band_high
    again = [tile for tile in range(count) if low <= likely[tile] <= high]
    sure = await asyncio.gather(*(alone(tile) for tile in again))
    return sorted([tile for tile in range(count) if likely[tile] > high] + [
        tile for tile, value in zip(again, sure, strict=True)
        if value >= settings.captcha_tile_threshold])


async def _in_the_grid(
    ask: Ask, image: bytes, dim: int, thing: str, *, both: bool
) -> list[float]:
    """One question about each tile of the whole picture; *both*: and its opposite."""
    questions: dict[str, Question] = {}
    for tile in range(dim * dim):
        row, col = divmod(tile, dim)
        questions[f"yes{tile}"] = {"type": "noul", "instructions": (
            f"Does the tile in row {row + 1}, column {col + 1} of this {dim}x{dim} grid "
            f"contain a {thing}?")}
        if both:
            questions[f"no{tile}"] = {"type": "noul", "instructions": (
                f"Is there no {thing} in row {row + 1}, column {col + 1} of this {dim}x{dim} "
                "grid?")}
    answers = (await ask([image], questions))["answers"]

    def likely(tile: int) -> float:
        yes = answers.get(f"yes{tile}", {}).get("noul")
        no = answers.get(f"no{tile}", {}).get("noul") if both else None
        if yes is None or both and no is None:
            return 0.0
        return yes if no is None else (yes + 1 - no) / 2

    return [likely(tile) for tile in range(dim * dim)]
