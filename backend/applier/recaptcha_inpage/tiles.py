"""Pure tile helpers (Python port of the pure parts of Captain's ``tiles.ts``).

No browser, no network. These back the four decision methods in
``solve_tiles.py``:

* ``category_from_target`` turns a reCAPTCHA prompt into a clean noun phrase.
* ``positional_instructions`` / ``per_tile_instructions`` / ``negative_instructions``
  are the question wordings for the positional, per-tile and ensemble methods.
* ``tile_overlaps`` and ``boxes_decisions`` turn the model's regions into a
  per-tile click decision for the boxes method.
* ``ensemble_prob`` averages a tile's two opposite framings.

``positional_questions`` and ``tiles_to_click`` are the simple whole-grid
helpers used by the positional method and its tests.
"""

from __future__ import annotations

import re
from typing import TypeGuard

# Known reCAPTCHA v2 categories, mapped to the noun phrase used in the question.
# A blind suffix-stripping heuristic is not used: it would mangle 'buses' ->
# 'buse' and 'stairs' -> 'stair'. Anything not listed keeps its cleaned phrase.
CATEGORY_SINGULARS: dict[str, str] = {
    "traffic lights": "traffic light",
    "buses": "bus",
    "bicycles": "bicycle",
    "motorcycles": "motorcycle",
    "taxis": "taxi",
    "cars": "car",
    "bridges": "bridge",
    "boats": "boat",
    "mountains": "mountain",
    "palm trees": "palm tree",
    "stairs": "stairs",
    "chimneys": "chimney",
    "fire hydrants": "fire hydrant",
    "parking meters": "parking meter",
    "tractors": "tractor",
    "trucks": "truck",
    "trains": "train",
    "stop signs": "stop sign",
    "fire trucks": "fire truck",
    "ambulances": "ambulance",
    "school buses": "school bus",
    "crosswalks": "crosswalk",
}

_SELECT_ALL = re.compile(
    r"^select\s+all\s+(?:images|squares|images\s+or\s+squares|squares\s+or\s+images)\s+"
    r"(?:that\s+)?(?:with|containing|contain|have|having|showing|show|of)\s+",
    re.IGNORECASE,
)
# The instruction tail the widget appends to the category. It belongs to the
# sentence on screen, not to the object the model is asked about.
_IF_NONE = re.compile(
    r"\s*[-\u2013\u2014]?\s*if\s+there\s+are\s+none,?\s*click\s+skip\.?$", re.IGNORECASE
)
_VERIFY_NONE_TAIL = re.compile(
    r"\s*[-\u2013\u2014]?\s*click\s+verify\s+once\s+there\s+are\s+none\s+left\.?$", re.IGNORECASE
)
_VERIFY_NONE_ONLY = re.compile(
    r"^click\s+verify\s+once\s+there\s+are\s+none\s+left\.?$", re.IGNORECASE
)
_SELECT_ALL_ONLY = re.compile(r"^select\s+all\s+(?:images|squares)\s*\.?$", re.IGNORECASE)
_CLICK_VERIFY_ONLY = re.compile(r"^click\s+verify\.?$", re.IGNORECASE)
_TRAILING_PUNCT = re.compile(r"[.!?,;:]+\s*$")
_LEADING_ARTICLE = re.compile(r"^(?:the|a|an)\s+", re.IGNORECASE)


def _clean_target(target: str) -> str:
    """Strip the prompt boilerplate, trailing punctuation and a leading article
    (Captain's ``cleanTarget``)."""
    text = (target or "").strip()
    text = _SELECT_ALL.sub("", text)
    text = _IF_NONE.sub("", text)
    text = _VERIFY_NONE_TAIL.sub("", text)
    text = _VERIFY_NONE_ONLY.sub("", text)
    text = _SELECT_ALL_ONLY.sub("", text)
    text = _CLICK_VERIFY_ONLY.sub("", text)
    text = _TRAILING_PUNCT.sub("", text).strip()
    text = _LEADING_ARTICLE.sub("", text).strip()
    return text


def category_from_target(prompt_text: str) -> str:
    """Turn a reCAPTCHA prompt into a clean category noun phrase.

    * 'Select all images with traffic lights' -> 'traffic light'
    * 'Select all squares containing crosswalks' -> 'crosswalk'
    * 'Select all images with buses' -> 'bus'
    * 'Select all images with stairs' -> 'stairs'
    * 'Click verify once there are none left' -> 'the requested object'
    """
    cleaned = _clean_target(prompt_text)
    if cleaned == "":
        return "the requested object"
    return CATEGORY_SINGULARS.get(cleaned.lower(), cleaned)


def default_criteria(category: str) -> dict[str, str]:
    """The per-tile criteria pair (Captain's ``defaultCriteria``)."""
    return {
        "true": "A " + category + " is visible, even if only part of it",
        "false": "No " + category + " is visible",
    }


def tile_key(row: int, col: int) -> str:
    """The question/answer key for a tile, 1-indexed (Captain's ``tile_R_C``)."""
    return f"tile_{row}_{col}"


def positional_instructions(row: int, col: int, rows: int, cols: int, category: str) -> str:
    """Captain's ``positionalInstructions`` (1-indexed row/col, NxN grid)."""
    return (
        f"Does the tile in row {row}, column {col} of this {rows}x{cols} grid contain a {category}?"
    )


def positional_questions(
    category: str,
    rows: int,
    cols: int,
    criteria: dict[str, str] | None = None,
) -> dict[str, dict]:
    """One ``noul`` question per tile, keyed ``tile_<row>_<col>`` (1-indexed).

    Row/column run 1..rows and 1..cols. ``criteria`` defaults to
    ``default_criteria(category)``.

    NOTE (deviation from a strict TS read): Captain's whole-grid ``positional``
    path sends the questions **without** criteria (``solveTiles`` passes
    ``criteria=undefined``). The brief for this port asks for criteria that
    describe the object, so they are included by default here. Pass
    ``criteria={}`` to omit them and match the TS exactly.
    """
    crit = default_criteria(category) if criteria is None else criteria
    questions: dict[str, dict] = {}
    for row in range(1, rows + 1):
        for col in range(1, cols + 1):
            q: dict = {
                "type": "noul",
                "instructions": positional_instructions(row, col, rows, cols, category),
            }
            if crit:
                q["criteria"] = crit
            questions[tile_key(row, col)] = q
    return questions


def tiles_to_click(
    answers: dict[str, dict],
    rows: int,
    cols: int,
    threshold: float = 0.5,
) -> list[tuple[int, int]]:
    """The (row, col) tiles to click, 1-indexed, in row-major order.

    A tile is clicked when its ``noul`` probability is >= ``threshold``. A tile
    whose question was refused (dropped from ``answers``) or never answered is
    left unclicked.
    """
    clicks: list[tuple[int, int]] = []
    for row in range(1, rows + 1):
        for col in range(1, cols + 1):
            answer = answers.get(tile_key(row, col))
            if not answer:
                continue
            p = answer.get("noul")
            if isinstance(p, (int, float)) and not isinstance(p, bool) and float(p) >= threshold:
                clicks.append((row, col))
    return clicks


def tile_index(row: int, col: int, cols: int) -> int:
    """The 0-based row-major index of a 1-indexed (row, col). The solver uses it
    to map a click back to a ``td.rc-imageselect-tile`` position."""
    return (row - 1) * cols + (col - 1)


# ── question wordings for the other methods ──────────────────────────────────
def per_tile_instructions(category: str) -> str:
    """The question for one cropped tile (Captain's ``perTileInstructions``)."""
    return "Does this image contain a " + category + "?"


def negative_instructions(row: int, col: int, rows: int, cols: int, category: str) -> str:
    """The inverted framing of a tile, for the ensemble method (Captain's
    ``negativeInstructions``). 1-indexed row/col."""
    return f"Is there no {category} in row {row}, column {col} of this {rows}x{cols} grid?"


def ensemble_prob(positive: float, negative: float) -> float:
    """Average a tile's two framings. The negative asks the opposite question,
    so its probability is inverted first (Captain: ``(pos + (1 - neg)) / 2``)."""
    return (positive + (1.0 - negative)) / 2.0


# ── boxes method: region coverage per tile ───────────────────────────────────
def _finite(value: object) -> TypeGuard[float]:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and value == value  # not NaN
        and value not in (float("inf"), float("-inf"))
    )


def tile_overlaps(boxes: list[dict], dim: int, pad_tiles: float = 0.0) -> list[float]:
    """The share of each tile covered by a region, as a fraction of the tile's
    own area (Captain's ``tileOverlaps``).

    Boxes are fractions of the image (top-left origin). ``pad_tiles`` grows every
    box by that share of a tile on each side before measuring, because the model
    draws a region around the core of an object and misses its edge tiles. A
    malformed or non-finite box contributes nothing.
    """
    size = 1.0 / dim
    amount = max(0.0, pad_tiles) * size
    out = [0.0] * (dim * dim)
    for box in boxes:
        top_raw, bottom_raw = box.get("top"), box.get("bottom")
        left_raw, right_raw = box.get("left"), box.get("right")
        if (
            not _finite(top_raw)
            or not _finite(bottom_raw)
            or not _finite(left_raw)
            or not _finite(right_raw)
        ):
            continue
        top = max(0.0, min(top_raw, bottom_raw) - amount)
        bottom = min(1.0, max(top_raw, bottom_raw) + amount)
        left = max(0.0, min(left_raw, right_raw) - amount)
        right = min(1.0, max(left_raw, right_raw) + amount)
        for tile in range(dim * dim):
            row = tile // dim
            col = tile % dim
            tile_left = col * size
            tile_top = row * size
            ix = max(0.0, min(right, tile_left + size) - max(left, tile_left))
            iy = max(0.0, min(bottom, tile_top + size) - max(top, tile_top))
            overlap = (ix * iy) / (size * size)
            if overlap > out[tile]:
                out[tile] = overlap
    return out


def boxes_decisions(overlaps: list[float], min_overlap: float) -> list[bool]:
    """One click decision per tile: click when a region covers at least
    ``min_overlap`` of it (Captain's ``boxesDecisions``). No band rule: an
    overlap is a coverage share, not a probability."""
    return [overlap >= min_overlap for overlap in overlaps]
