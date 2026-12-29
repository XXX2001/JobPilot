"""In-page reCAPTCHA v2 solver.

A Python port of the core of an open-source TypeScript reCAPTCHA solver that
drives JobPilot's own already-open Playwright page — no second browser. The
public entry point is :func:`solve_recaptcha_in_page`; it returns the
``g-recaptcha-response`` token on success or ``None`` on failure, and never
raises. The decision of which tiles to click is in :func:`solve_tiles`, which
offers four methods (positional, perTile, ensemble, boxes). It is wired into
``backend.applier.captcha_handler`` behind the ``captcha_solver_enabled`` flag
and a ``model_reachable`` gate.
"""

from __future__ import annotations

from .crops import crop_tiles
from .decisions import (
    DecisionError,
    at_least_min_side,
    boxes_of,
    boxes_question,
    decide,
    model_reachable,
    parse_answer,
    to_data_url,
)
from .solve_tiles import solve_tiles
from .solver import solve_recaptcha_in_page
from .tiles import (
    boxes_decisions,
    category_from_target,
    ensemble_prob,
    positional_questions,
    tile_overlaps,
    tiles_to_click,
)

__all__ = [
    "solve_recaptcha_in_page",
    "solve_tiles",
    "model_reachable",
    "decide",
    "parse_answer",
    "to_data_url",
    "at_least_min_side",
    "boxes_question",
    "boxes_of",
    "DecisionError",
    "category_from_target",
    "positional_questions",
    "tiles_to_click",
    "tile_overlaps",
    "boxes_decisions",
    "ensemble_prob",
    "crop_tiles",
]
