"""In-page reCAPTCHA v2 solve loop (Python port of Captain's ``solve.ts`` +
``page.ts``), driving a Playwright page the caller already owns.

This is a faithful, bounded Phase-1 port of Captain's reCAPTCHA v2 solver. It
takes JobPilot's **own** already-open Playwright page — it never launches or
connects a browser — clicks the anchor checkbox, and solves the image challenge
by screenshotting the whole ``#rc-imageselect-target`` grid, asking a local
decision model one ``noul`` question per tile (the "positional" method),
clicking the tiles the model marks, pressing verify bound to the widget's own
``userverify`` XHR, and reading the verdict. On success it returns the
``g-recaptcha-response`` token; on any failure or timeout it returns ``None``.
It NEVER raises.

Integration: ``backend.applier.captcha_handler.check_and_handle_captcha`` calls
``_try_inpage_solve`` here first, when ``settings.captcha_solver_enabled`` is set
and a model URL is configured, behind a ``model_reachable`` gate — keeping the
automated-first -> human-fallback contract. Everything this module needs comes
through arguments (model URL, model name, key, timeouts), so it carries no
JobPilot config and can run standalone on another machine.

Order of operations mirrors the TS: server ``userverify`` verdict wins, then the
anchor's solved state, then the DOM error/text classification. The verify press
is bound to the widget's own response (``expect_response``) — a press with no
response is treated as "did not register" and retried, never as a verdict.

The decision of which tiles to click is delegated to ``solve_tiles``: the four
methods (positional, perTile, ensemble, boxes), the uncertainty-band re-ask, and
image upscaling all live there. This module selects the method per grid (the
4x4 "squares" variant is a region question, solved with ``boxes``; a 3x3 grid
uses the configured method, positional by default), screenshots the grid, drives
the clicks, presses verify bound to the widget's own response, and reads the
verdict.

Scope and deferrals:
  * A dynamic-tile pass (3x3 "...until there are none left"): after a click,
    tiles the widget marks ``rc-imageselect-dynamic-selected`` are reset, their
    replacements are awaited, and the whole grid is re-answered, capped by
    ``max_dynamic_passes``.
  * Deferred (clear TODOs, never faked): the multicaptcha reload sequences and
    the reload-on-uncertainty heuristic.
"""

from __future__ import annotations

import logging
import re
import time
from typing import Any, Callable

import httpx
from playwright.async_api import Frame, Page
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from . import dom, humanize
from .decisions import decide
from .solve_tiles import solve_tiles
from .widget import classify_press, watch_widget

_LOG = logging.getLogger(__name__)

# The endpoints that acknowledge a button press.
SUBMIT_ACK = re.compile(r"/recaptcha/(api2|enterprise)/userverify")
RELOAD_ACK = re.compile(r"/recaptcha/(api2|enterprise)/reload")
ADVANCE_ACK = re.compile(r"/recaptcha/(api2|enterprise)/(payload|userverify)")

# Safety nets (ms). They cap waits; the real signals are the widget's responses.
_FIRST_CHALLENGE_WAIT_MS = 30_000
_VERDICT_WAIT_MS = 15_000
_TOKEN_WAIT_MS = 5_000
_PRESS_ACK_WAIT_MS = 2_500
_REPLACEMENT_WAIT_MS = 8_000


def _blocked(text: str) -> bool:
    return bool(re.search(r"try again later", text or "", re.IGNORECASE))


async def _read_token_bounded(page: Page, timeout_ms: float) -> str:
    """Poll the textarea until the widget writes the token or the wait runs out.
    The widget fills it after the response that carries it, so one read right
    after the acknowledgement is usually too early (Captain's
    ``readTokenBounded``)."""
    deadline = time.monotonic() + timeout_ms / 1000.0
    while True:
        value = await dom.read_token(page)
        if value:
            return value
        if time.monotonic() >= deadline:
            return ""
        await humanize.random_delay(200, 300)


async def _click_with_ack(
    page: Page,
    click: Callable[[], Any],
    ack: re.Pattern,
    timeout_ms: float,
) -> bool:
    """Run ``click`` and wait for a response whose URL matches ``ack``. A missing
    response means the press did not register (Captain's ``clickWithAck``)."""
    try:
        async with page.expect_response(
            lambda r: bool(ack.search(r.url)), timeout=timeout_ms
        ) as info:
            await click()
        await info.value
        return True
    except PlaywrightTimeoutError:
        return False
    except Exception:
        return False


async def _press_reload(page: Page, frame: Frame, pace: float, ack_timeout_ms: float) -> bool:
    """Press the reload button bound to its own ``reload`` response, mouse first
    then a DOM click. Returns whether the widget answered (Captain's
    ``pressReload``)."""
    for method in ("mouse", "dom"):
        target = None
        if method == "mouse":
            try:
                target = await dom.reload_box(frame)
            except Exception:
                target = None

        async def _do() -> None:
            if method == "dom":
                await dom.press_reload_dom(frame)
            elif target:
                await humanize.human_click_box(page, target, pace)

        if await _click_with_ack(page, _do, RELOAD_ACK, ack_timeout_ms):
            await dom.wait_for_grid_ready(frame)
            return True
    return False


async def _grid_pass(
    page: Page,
    frame: Frame,
    *,
    target: str,
    rows: int,
    cols: int,
    method: str,
    model_url: str,
    model_name: str,
    api_key: str,
    model_timeout_s: float,
    pace: float,
    band_low: float,
    band_high: float,
    tile_threshold: float,
    min_overlap: float,
    box_pad: float,
    per_tile_concurrency: int,
    log: logging.Logger,
) -> tuple[list[int], dict[int, str]]:
    """One pass over the whole grid: screenshot it, ask ``solve_tiles`` which
    tiles hold the target with ``method``, click the ones not already selected.

    Returns ``(clicked_tile_indices, tracked)`` where ``tracked`` maps a
    dynamic-selected tile index to the image src it carried at click time.
    """
    await dom.wait_for_grid_ready(frame)
    # The grid exactly as the browser renders it. The payload URL is never
    # fetched: a second request for it comes back degraded.
    image = await dom.screenshot_grid(frame)
    dim = rows  # the grid is square; rows == cols

    # One HTTP client for the whole pass, shared across the method's concurrent
    # per-tile requests; decide() does not close a client it did not create.
    client = httpx.AsyncClient(timeout=model_timeout_s)

    async def decide_fn(images: list[bytes | str], questions: dict[str, Any]) -> dict[str, Any]:
        return await decide(
            model_url,
            model_name,
            images,
            questions,
            api_key=api_key,
            timeout_s=model_timeout_s,
            http_client_factory=lambda: client,
        )

    try:
        solved = await solve_tiles(
            decide_fn,
            image=image,
            dim=dim,
            target=target,
            method=method,
            concurrency=per_tile_concurrency,
            min_overlap=min_overlap,
            box_pad=box_pad,
            band_low=band_low,
            band_high=band_high,
            threshold=tile_threshold,
            logger=log,
        )
    finally:
        await client.aclose()
    to_click = solved["clicks"]  # 0-based row-major tile indices
    log.debug("recaptcha grid pass: method=%s clicks=%s", method, to_click)

    boxes = await dom.tile_boxes(frame)
    by_index = {b["index"]: b for b in boxes}
    fresh = await dom.read_round_state(frame)
    already = fresh.get("selected") or []

    clicked: list[int] = []
    tracked: dict[int, str] = {}
    pre_srcs = fresh.get("tileSrcs") or []
    for idx in to_click:
        if idx < len(already) and already[idx]:
            # Already selected right now: clicking again would toggle it off.
            continue
        box = by_index.get(idx)
        if not box:
            continue
        await humanize.human_click_box(page, box, pace)
        await humanize.random_delay(180 * pace, 420 * pace)
        clicked.append(idx)
        # Register a dynamic tile at the click: the widget replaces it ~1 s
        # later, so a read taken after the whole pass would already hold the new
        # image and the replacement would never be seen.
        after_tile = None
        try:
            after_tile = await dom.read_tile_state(frame, idx)
        except Exception:
            after_tile = None
        if after_tile and after_tile.get("dynamicSelected"):
            tracked[idx] = pre_srcs[idx] if idx < len(pre_srcs) else ""
            try:
                await dom.reset_dynamic_tile(frame, idx)
            except Exception:
                pass
    # TODO(phase2): Captain re-clicks model-requested tiles that did not register
    # (a missed humanised click); Phase 1 relies on the round loop to recover.
    return clicked, tracked


async def _await_replacements(frame: Frame, pending: dict[int, str], timeout_ms: float) -> None:
    """Wait until every pending tile shows a new, non-empty image (or the wait
    runs out). An empty src is not a replacement: mid-fade the tile has none."""
    deadline = time.monotonic() + timeout_ms / 1000.0
    while pending:
        if dom.is_frame_detached(frame):
            return
        try:
            states = await dom.read_tile_states(frame)
        except Exception:
            states = []
        by_index = {s["index"]: s for s in states}
        for idx in list(pending.keys()):
            s = by_index.get(idx)
            if s and s.get("src") and s["src"] != pending[idx]:
                pending.pop(idx, None)
        if not pending or time.monotonic() >= deadline:
            return
        await humanize.random_delay(200, 300)


async def _press_verify(page: Page, frame: Frame, pace: float, ack_timeout_ms: float) -> bool:
    """Press verify bound to the widget's ``userverify`` (or advance) response,
    mouse first then DOM. Returns whether the widget answered."""
    before = await dom.read_round_state(frame)
    kind = dom.button_kind(before.get("verifyLabel"))
    ack = ADVANCE_ACK if kind in ("next", "skip") else SUBMIT_ACK

    for method in ("mouse", "dom"):
        target = None
        if method == "mouse":
            try:
                target = await dom.verify_box(frame)
            except Exception:
                target = None

        async def _do() -> None:
            if method == "dom":
                await dom.press_verify_dom(frame)
            elif target:
                await humanize.human_click_box(page, target, pace)

        if await _click_with_ack(page, _do, ack, ack_timeout_ms):
            return True
    return False


async def _read_verdict(
    page: Page, watch, target_before: str, image_hash_before: str | None
) -> str:
    """Read the verdict after an acked press, priority: server userverify value
    -> anchor solved -> DOM error/text classification. Returns one of 'solved',
    'rejection', 'continuation', 'blocked', 'unknown'."""
    deadline = time.monotonic() + _VERDICT_WAIT_MS / 1000.0
    rejected_at = 0.0
    while time.monotonic() < deadline:
        await watch.idle()
        server = watch.verdict
        if server == 1:
            return "solved"
        if server == 0:
            rejected_at = rejected_at or time.monotonic()
            # Give the page a moment to show "also check the new images".
            if time.monotonic() - rejected_at > 2.0:
                return "rejection"
        # The anchor coming back checked is the widget's own solved signal.
        if server != 0 and await dom.is_solved(page):
            return "solved"
        current = dom.bframe(page)
        if not current or dom.is_frame_detached(current):
            # Frame gone: only trust it as solved if the anchor agrees.
            if await dom.is_solved(page):
                return "solved"
            await humanize.random_delay(200, 300)
            continue
        try:
            read = await dom.read_round_state(current)
        except Exception:
            await humanize.random_delay(200, 300)
            continue
        if _blocked(read.get("bodyText", "")):
            return "blocked"
        classified = classify_press(
            {
                "framePresent": True,
                "errors": read.get("errors") or [],
                "targetBefore": target_before,
                "targetAfter": read.get("target"),
                "imageHashBefore": image_hash_before,
                "imageHashAfter": dom.hash_image_src(read.get("imageSrc")),
            }
        )
        if classified in ("rejection", "continuation"):
            return classified
        # TODO(phase2): 'sequence-advance' (a NEXT/SKIP 4x4 / multicaptcha step)
        # falls through to 'unknown' here; multicaptcha sequences are deferred.
        await humanize.random_delay(200, 300)
    return "unknown"


async def solve_recaptcha_in_page(
    page: Page,
    *,
    model_url: str,
    model_name: str = "d1-2B",
    api_key: str = "",
    model_timeout_s: float = 30.0,
    max_rounds: int = 8,
    pace: float = 0.05,
    max_dynamic_passes: int = 6,
    method: str = "perTile",
    method_4x4: str = "boxes",
    band_low: float = 0.35,
    band_high: float = 0.65,
    tile_threshold: float = 0.5,
    min_overlap: float = 0.05,
    box_pad: float = 0.1,
    per_tile_concurrency: int = 16,
    logger: logging.Logger | None = None,
) -> str | None:
    """Solve the reCAPTCHA v2 widget on ``page`` in place. Returns the
    ``g-recaptcha-response`` token on success, or ``None`` on failure/timeout.
    Never raises.

    ``page`` is JobPilot's own open page; this function does not create or
    connect a browser. ``model_url`` points at the decision model's
    OpenRouter-compatible ``/api/v1/decisions`` server.

    ``method`` is the decision method for a 3x3 grid (``perTile`` by default — the
    one that solved a live widget in testing; ``positional`` and ``ensemble`` cost
    fewer model calls). ``method_4x4`` is the method for the 4x4 "squares" variant
    (``boxes`` by default, a region question). The remaining knobs pass straight to
    ``solve_tiles``.
    """
    log = logger or _LOG
    watch = watch_widget(page)
    try:
        await dom.click_checkbox(page, pace)

        # The widget's first move: a token, or a challenge grid.
        deadline = time.monotonic() + _FIRST_CHALLENGE_WAIT_MS / 1000.0
        challenge_up = False
        while time.monotonic() < deadline and not challenge_up:
            if await dom.is_solved(page):
                token = await _read_token_bounded(page, _TOKEN_WAIT_MS)
                return token or None
            candidate = dom.bframe(page)
            if candidate and not dom.is_frame_detached(candidate):
                try:
                    state = await dom.read_challenge(candidate)
                except Exception:
                    state = None
                if state and state.get("hasTable") and state.get("tileCount", 0) > 0:
                    challenge_up = True
            if not challenge_up:
                await humanize.random_delay(200, 300)

        if not challenge_up:
            log.info("recaptcha: no challenge grid appeared after the checkbox click")
            # The anchor may have solved silently (no-challenge path).
            if await dom.is_solved(page):
                token = await _read_token_bounded(page, _TOKEN_WAIT_MS)
                return token or None
            return None

        for round_no in range(1, max_rounds + 1):
            frame = dom.bframe(page)
            if not frame or dom.is_frame_detached(frame):
                log.info("recaptcha: challenge frame gone at round %d", round_no)
                break
            try:
                state = await dom.read_challenge(frame)
            except Exception:
                log.info("recaptcha: could not read challenge at round %d", round_no, exc_info=True)
                break
            if not state.get("hasTable") or state.get("tileCount", 0) == 0:
                log.info("recaptcha: no grid at round %d", round_no)
                break
            if _blocked(state.get("bodyText", "")):
                log.info("recaptcha: rate-limited ('try again later')")
                break

            tile_count = state["tileCount"]
            rows = cols = 4 if tile_count > 9 else 3
            target = state.get("target", "")
            dynamic = dom.is_dynamic_challenge(target, tile_count) or (
                bool(watch.meta) and watch.meta.get("challengeType") == "dynamic"
            )
            # The 4x4 "squares" variant is a region question: a tile is a slice of
            # one photo, so it is solved with boxes, not per-cell probabilities.
            grid_method = method_4x4 if tile_count > 9 else method

            clicked, tracked = await _grid_pass(
                page,
                frame,
                target=target,
                rows=rows,
                cols=cols,
                method=grid_method,
                model_url=model_url,
                model_name=model_name,
                api_key=api_key,
                model_timeout_s=model_timeout_s,
                pace=pace,
                band_low=band_low,
                band_high=band_high,
                tile_threshold=tile_threshold,
                min_overlap=min_overlap,
                box_pad=box_pad,
                per_tile_concurrency=per_tile_concurrency,
                log=log,
            )

            # ---- basic dynamic pass: re-answer the grid as tiles are replaced ----
            if dynamic:
                pending = dict(tracked)
                passes = 0
                while pending and passes < max_dynamic_passes:
                    passes += 1
                    await _await_replacements(frame, pending, _REPLACEMENT_WAIT_MS)
                    if dom.is_frame_detached(frame):
                        break
                    clicked2, tracked2 = await _grid_pass(
                        page,
                        frame,
                        target=target,
                        rows=rows,
                        cols=cols,
                        method=grid_method,
                        model_url=model_url,
                        model_name=model_name,
                        api_key=api_key,
                        model_timeout_s=model_timeout_s,
                        pace=pace,
                        band_low=band_low,
                        band_high=band_high,
                        tile_threshold=tile_threshold,
                        min_overlap=min_overlap,
                        box_pad=box_pad,
                        per_tile_concurrency=per_tile_concurrency,
                        log=log,
                    )
                    pending = dict(tracked2)
                    if not clicked2 and not tracked2:
                        break

            # Hash the grid image right before the press (Captain reads it here),
            # so a dynamic round's mid-round tile replacements are reflected when
            # the verdict classifier compares before/after. (critic finding #3)
            try:
                before_press = await dom.read_round_state(frame)
            except Exception:
                before_press = {}
            image_hash_before = dom.hash_image_src(before_press.get("imageSrc"))

            # ---- the press, bound to the widget's own response ----
            watch.verdict = None
            acked = await _press_verify(page, frame, pace, _PRESS_ACK_WAIT_MS)
            if not acked:
                # An unanswered press is not the end while a reload still answers:
                # answering the same grid again repeats the miss, so take a fresh
                # challenge. Only an ignored reload ends the attempt. (A page-level
                # rejection is also a reason to reload; see widget.local_rejection,
                # recorded by Captain but not acted on differently here in Phase 1.)
                if not await _press_reload(page, frame, pace, _PRESS_ACK_WAIT_MS):
                    log.info("recaptcha: verify and reload both went unanswered; giving up")
                    break
                await humanize.random_delay(600 * pace, 1000 * pace)
                continue

            verdict = await _read_verdict(page, watch, target, image_hash_before)
            log.debug("recaptcha round %d verdict=%s", round_no, verdict)

            if verdict == "continuation":
                current = dom.bframe(page)
                if current and not dom.is_frame_detached(current):
                    if not await _press_reload(page, current, pace, _PRESS_ACK_WAIT_MS):
                        log.info("recaptcha: continuation reload went unanswered; giving up")
                        break
                await humanize.random_delay(600 * pace, 1000 * pace)
                continue

            if verdict == "solved":
                token = await _read_token_bounded(page, _TOKEN_WAIT_MS)
                if token:
                    return token
                log.info("recaptcha: widget reported solved but no token reached the page")
                break

            if verdict == "blocked":
                log.info("recaptcha: rate-limited after press")
                break

            # rejection / unknown: the widget shows the next grid; read it next round.
            await humanize.random_delay(600 * pace, 1000 * pace)

        return None
    except Exception:  # noqa: BLE001 - must never raise; the human path is the fallback
        log.warning("recaptcha in-page solve raised; returning None", exc_info=True)
        return None
    finally:
        # The session belongs to the caller; only the response listener is ours.
        watch.dispose()
