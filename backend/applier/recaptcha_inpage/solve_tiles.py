"""Turn one challenge grid image into a per-tile click list (Python port of
Captain's ``solveTiles``).

Four methods decide which tiles hold the target, selected by the caller:

* ``positional`` — one request, the whole grid as a single image, one question
  per cell. Cheap; the model must localise inside the grid.
* ``perTile`` — one request per cropped tile. A clean single-tile classification,
  the easiest task for the model, at the cost of N requests.
* ``ensemble`` — one request with two opposite framings per tile, averaged, to
  cancel a framing bias.
* ``boxes`` — one request for the object regions; a tile is clicked when a region
  covers at least ``min_overlap`` of it. The method of choice for the 4x4
  "squares" variant, where a tile is a slice of one photo.

On top of a probability method a **band rule** applies: a tile whose probability
lands outside ``[band_low, band_high]`` is decided at once (click when above the
band); a tile inside the band is uncertain and is re-asked on its own as a clean
cropped tile, and that answer decides. The band rule does not apply to ``boxes``:
an overlap is a coverage share, not a probability.

The model call is injected as ``decide_fn`` so this module needs no network of
its own and no app config, and a test can drive every method with a fake. It
raises nothing of its own beyond what ``decide_fn`` or cropping raise; the caller
(the solver) treats any failure as "no token" and falls back to the human.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Awaitable, Callable

from .crops import crop_tiles
from .decisions import boxes_of, boxes_question, noul_of
from .tiles import (
    category_from_target,
    default_criteria,
    ensemble_prob,
    negative_instructions,
    per_tile_instructions,
    positional_instructions,
    tile_key,
    tile_overlaps,
)

# The API accepts at most this many named questions in one request.
_MAX_QUESTIONS = 128

_LOG = logging.getLogger(__name__)

DecideFn = Callable[[list[bytes | str], dict[str, Any]], Awaitable[dict[str, Any]]]


def _log_missing(log: logging.Logger, method: str, missing: int, total: int) -> None:
    """Make a missing/refused answer visible instead of silently clicking
    nothing. All answers missing is a systematic fault (the server keying
    answers differently, say), worth a warning; a few is an ordinary refusal."""
    if total and missing >= total:
        log.warning(
            "%s: all %d tile answers missing; the model server may be answering differently",
            method,
            total,
        )
    elif missing:
        log.debug("%s: %d/%d tile answers missing", method, missing, total)


def _noul(instructions: str, criteria: dict[str, str] | None) -> dict[str, Any]:
    question: dict[str, Any] = {"type": "noul", "instructions": instructions}
    if criteria:
        question["criteria"] = criteria
    return question


async def _map_limit(items: list, limit: int, fn: Callable[[int], Awaitable[Any]]) -> list:
    """Run ``fn(index)`` for each item with at most ``limit`` in flight, keeping
    the results in order (Captain's ``mapLimit``)."""
    results: list[Any] = [None] * len(items)
    if not items:
        return results
    width = max(1, min(limit, len(items)))
    nxt = 0
    lock = asyncio.Lock()

    async def worker() -> None:
        nonlocal nxt
        while True:
            async with lock:
                index = nxt
                nxt += 1
            if index >= len(items):
                return
            results[index] = await fn(index)

    await asyncio.gather(*(worker() for _ in range(width)))
    return results


async def _run_positional(
    decide_fn: DecideFn,
    image: bytes,
    dim: int,
    category: str,
    criteria: dict[str, str] | None,
    log: logging.Logger,
) -> list[float]:
    questions: dict[str, Any] = {}
    for tile in range(dim * dim):
        row, col = tile // dim + 1, tile % dim + 1
        questions[tile_key(row, col)] = _noul(
            positional_instructions(row, col, dim, dim, category), criteria
        )
    result = await decide_fn([image], questions)
    answers = result.get("answers", {})
    probabilities: list[float] = []
    missing = 0
    for tile in range(dim * dim):
        row, col = tile // dim + 1, tile % dim + 1
        value = noul_of(answers, tile_key(row, col))
        if value is None:
            missing += 1
            probabilities.append(0.0)
        else:
            probabilities.append(value)
    _log_missing(log, "positional", missing, dim * dim)
    return probabilities


async def _run_per_tile(
    decide_fn: DecideFn, crops: list[bytes], category: str, concurrency: int, log: logging.Logger
) -> list[float]:
    criteria = default_criteria(category)
    question = {"hit": _noul(per_tile_instructions(category), criteria)}
    missing = {"n": 0}

    async def ask(index: int) -> float:
        result = await decide_fn([crops[index]], question)
        value = noul_of(result.get("answers", {}), "hit")
        if value is None:
            missing["n"] += 1
            return 0.0
        return value

    probabilities = await _map_limit(crops, concurrency, ask)
    _log_missing(log, "perTile", missing["n"], len(crops))
    return probabilities


async def _run_ensemble(
    decide_fn: DecideFn,
    image: bytes,
    dim: int,
    category: str,
    criteria: dict[str, str] | None,
    log: logging.Logger,
) -> list[float]:
    questions: dict[str, Any] = {}
    order: list[tuple[int, str, str]] = []
    for tile in range(dim * dim):
        row, col = tile // dim + 1, tile % dim + 1
        pos = tile_key(row, col) + "_pos"
        neg = tile_key(row, col) + "_neg"
        questions[pos] = _noul(positional_instructions(row, col, dim, dim, category), criteria)
        questions[neg] = _noul(negative_instructions(row, col, dim, dim, category), criteria)
        order.append((tile, pos, neg))

    entries = list(questions.items())
    merged: dict[str, Any] = {}
    for start in range(0, len(entries), _MAX_QUESTIONS):
        chunk = dict(entries[start : start + _MAX_QUESTIONS])
        result = await decide_fn([image], chunk)
        merged.update(result.get("answers", {}))

    probabilities = [0.0] * (dim * dim)
    missing = 0
    for tile, pos, neg in order:
        p = noul_of(merged, pos)
        n = noul_of(merged, neg)
        if p is None or n is None:
            missing += 1
            probabilities[tile] = 0.0
        else:
            probabilities[tile] = ensemble_prob(p, n)
    _log_missing(log, "ensemble", missing, dim * dim)
    return probabilities


async def _run_boxes(
    decide_fn: DecideFn, image: bytes, dim: int, category: str, box_pad: float, log: logging.Logger
) -> tuple[list[float], list[dict]]:
    question = {
        "boxes": boxes_question(
            "The full extent of every " + category + " in this image, from edge to edge.", 8
        )
    }
    result = await decide_fn([image], question)
    regions = boxes_of(result.get("answers", {}), "boxes")
    if not regions:
        log.debug("boxes: the model returned no regions")
    return tile_overlaps(regions, dim, box_pad), regions


async def solve_tiles(
    decide_fn: DecideFn,
    *,
    image: bytes,
    dim: int,
    target: str,
    method: str,
    criteria: dict[str, str] | None = None,
    fallback: bool = True,
    concurrency: int = 16,
    min_overlap: float = 0.05,
    box_pad: float = 0.1,
    band_low: float = 0.35,
    band_high: float = 0.65,
    threshold: float = 0.5,
    logger: logging.Logger | None = None,
) -> dict[str, Any]:
    """Solve one grid image into a 0-based row-major click list.

    Returns ``{"method", "clicks": [tile_index, ...], "boxes": list | None,
    "probabilities": [float, ...]}``. ``clicks`` is what the solver clicks; the
    other fields are for logging and tests.
    """
    log = logger or _LOG
    category = category_from_target(target)
    count = dim * dim
    crops: list[bytes] | None = None

    async def tiles() -> list[bytes]:
        nonlocal crops
        if crops is None:
            crops = crop_tiles(image, dim)
        return crops

    boxes: list[dict] | None = None
    if method == "boxes":
        overlaps, boxes = await _run_boxes(decide_fn, image, dim, category, box_pad, log)
        clicks = [tile for tile in range(count) if overlaps[tile] >= min_overlap]
        return {"method": method, "clicks": clicks, "boxes": boxes, "probabilities": overlaps}

    if method == "positional":
        probabilities = await _run_positional(decide_fn, image, dim, category, criteria, log)
    elif method == "perTile":
        probabilities = await _run_per_tile(decide_fn, await tiles(), category, concurrency, log)
    elif method == "ensemble":
        probabilities = await _run_ensemble(decide_fn, image, dim, category, criteria, log)
    else:
        raise ValueError("unknown solver method: " + str(method))

    # The band rule: decide the confident tiles now, re-ask the uncertain ones as
    # clean crops.
    click_flags: list[bool] = [False] * count
    in_band: list[int] = []
    for tile in range(count):
        base = probabilities[tile]
        if base < band_low or base > band_high:
            click_flags[tile] = base > band_high
        else:
            in_band.append(tile)
            if not fallback:
                click_flags[tile] = base >= threshold

    if fallback and in_band:
        crops_now = await tiles()
        criteria_reask = default_criteria(category)
        question = {"hit": _noul(per_tile_instructions(category), criteria_reask)}
        missing = {"n": 0}

        async def reask(i: int) -> float:
            tile = in_band[i]
            result = await decide_fn([crops_now[tile]], question)
            value = noul_of(result.get("answers", {}), "hit")
            if value is None:
                missing["n"] += 1
                return 0.0
            return value

        values = await _map_limit(in_band, concurrency, reask)
        _log_missing(log, "band re-ask", missing["n"], len(in_band))
        for i, tile in enumerate(in_band):
            click_flags[tile] = values[i] >= threshold

    clicks = [tile for tile in range(count) if click_flags[tile]]
    return {"method": method, "clicks": clicks, "boxes": boxes, "probabilities": probabilities}
