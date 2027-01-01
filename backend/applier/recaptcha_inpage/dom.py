"""reCAPTCHA v2 widget DOM access (Python port of Captain's ``dom.ts`` plus the
``clickCheckbox`` helper from ``page.ts``).

Everything reads the challenge through the live cross-origin Playwright
``Frame`` object (the one whose URL contains ``/recaptcha/api2/bframe``), never
the top document — a top-frame ``document.querySelector`` cannot reach into the
widget's iframes. The anchor checkbox and the solved/token reads use a
``frame_locator``, which Playwright resolves across origins.

The selectors are Captain's, verified against a live widget. They are the part
most likely to need adjusting if Google changes the widget.
"""

from __future__ import annotations

import asyncio
import hashlib
import re
import time
from typing import Any

from playwright.async_api import Frame, Page

from . import humanize

ANCHOR_IFRAME = 'iframe[title="reCAPTCHA"]'
CHALLENGE_IFRAME = 'iframe[title^="recaptcha challenge"]'
BFRAME_URL_FRAGMENT = "/recaptcha/api2/bframe"

GRID_TARGET = "#rc-imageselect-target"
GRID_TABLE = 'table[class*="rc-imageselect-table"]'
TILE = "td.rc-imageselect-tile"
VERIFY_BUTTON = "#recaptcha-verify-button"
RELOAD_BUTTON = "#recaptcha-reload-button"
INSTRUCTIONS = ".rc-imageselect-instructions"
CAROUSEL = ".rc-imageselect-carousel-instructions"
ANCHOR_CHECKBOX = "#recaptcha-anchor"
TOKEN_TEXTAREA = 'textarea[name="g-recaptcha-response"]'
PAYLOAD_IMAGE = "img.rc-imageselect-image"

# The visible error nodes the widget uses.
ERROR_NODES = ", ".join(
    [
        ".rc-imageselect-incorrect-response",
        ".rc-imageselect-error-select-more",
        ".rc-imageselect-error-dynamic-more",
        ".rc-imageselect-error-select-something",
        ".rc-imageselect-error-message",
    ]
)

# The dynamic variant asks for the same target until no matching tile is left.
DYNAMIC_TARGET = re.compile(r"none left|until there are none", re.IGNORECASE)


# ── frame discovery ──────────────────────────────────────────────────────────
def bframe(page: Page) -> Frame | None:
    """The live challenge frame object, or ``None`` when no challenge is up."""
    for frame in page.frames:
        if BFRAME_URL_FRAGMENT in frame.url:
            return frame
    return None


def is_frame_detached(frame: Frame) -> bool:
    return frame.is_detached()


# ── anchor / token ───────────────────────────────────────────────────────────
async def is_solved(page: Page) -> bool:
    """True when the anchor checkbox reports ``aria-checked == "true"``."""
    anchor = page.frame_locator(ANCHOR_IFRAME).locator(ANCHOR_CHECKBOX)
    try:
        if await anchor.count() == 0:
            return False
        return (await anchor.get_attribute("aria-checked")) == "true"
    except Exception:
        return False


async def read_token(page: Page) -> str:
    """The token from the hidden textarea, read from the page or any frame.

    No auto-waiting locator: the caller polls, and a locator would block for its
    whole timeout on a scope that has no textarea.
    """
    js = (
        "() => { const el = document.querySelector('"
        + TOKEN_TEXTAREA
        + "'); return el ? el.value : ''; }"
    )

    async def _read(scope: Page | Frame) -> str:
        try:
            return await scope.evaluate(js) or ""
        except Exception:
            return ""

    value = await _read(page)
    if value:
        return value
    for frame in page.frames:
        value = await _read(frame)
        if value:
            return value
    return ""


async def click_checkbox(page: Page, pace: float = 1.0) -> dict[str, float] | None:
    """Click the anchor checkbox with a humanised mouse move (Captain's
    ``clickCheckbox`` from page.ts)."""
    frame = page.locator(ANCHOR_IFRAME).first
    await frame.evaluate("e => e.scrollIntoView({block: 'center', behavior: 'instant'})")
    anchor = page.frame_locator(ANCHOR_IFRAME).first.locator(ANCHOR_CHECKBOX)
    box = await anchor.bounding_box()
    if not box:
        raise RuntimeError("anchor checkbox has no box")
    return await humanize.human_click_box(page, box, pace)


# ── challenge reads ──────────────────────────────────────────────────────────
_READ_CHALLENGE_JS = r"""
(opts) => {
  const table = document.querySelector(opts.gridTarget) || document.querySelector(opts.gridTable);
  const instructions = document.querySelector(opts.instructionsSelector);
  const tiles = Array.from(document.querySelectorAll(opts.tileSelector));
  const visible = (el) =>
    !!el && getComputedStyle(el).display !== 'none' && el.getBoundingClientRect().width > 0;
  const isSelected = (tile) =>
    tile.className.includes('selected') ||
    ((tile.querySelector('.rc-image-tile-wrapper') || {}).className || '').includes('selected');
  const verify = document.querySelector(opts.verifySelector);
  const errors = Array.from(document.querySelectorAll(opts.errorSelector)).filter(visible);
  return {
    hasTable: !!table,
    tableClass: table ? table.getAttribute('class') : null,
    target: instructions ? ((instructions.innerText || '').replace(/\s+/g, ' ').trim()) : '',
    carousel: !!document.querySelector(opts.carouselSelector),
    tileCount: tiles.length,
    selected: tiles.map(isSelected),
    verifyLabel: verify ? ((verify.innerText || '').trim()) : null,
    errors: errors.map((el) => (el.innerText || '').replace(/\s+/g, ' ').trim()),
    bodyText: ((document.body && document.body.innerText) || '').replace(/\s+/g, ' ').slice(0, 400),
  };
}
"""


async def read_challenge(frame: Frame) -> dict[str, Any]:
    """One snapshot of the live challenge frame: prompt, grid size, per-tile
    selection, verify label, visible errors and body text."""
    return await frame.evaluate(
        _READ_CHALLENGE_JS,
        {
            "gridTarget": GRID_TARGET,
            "gridTable": GRID_TABLE,
            "tileSelector": TILE,
            "instructionsSelector": INSTRUCTIONS,
            "carouselSelector": CAROUSEL,
            "verifySelector": VERIFY_BUTTON,
            "errorSelector": ERROR_NODES,
        },
    )


_READ_ROUND_STATE_JS = r"""
(opts) => {
  const table = document.querySelector(opts.gridTarget) || document.querySelector(opts.gridTable);
  const instructions = document.querySelector(opts.instructionsSelector);
  const tiles = Array.from(document.querySelectorAll(opts.tileSelector));
  const visible = (el) =>
    !!el && getComputedStyle(el).display !== 'none' && el.getBoundingClientRect().width > 0;
  const isSelected = (tile) =>
    tile.className.includes('selected') ||
    ((tile.querySelector('.rc-image-tile-wrapper') || {}).className || '').includes('selected');
  const verify = document.querySelector(opts.verifySelector);
  const errors = Array.from(document.querySelectorAll(opts.errorSelector)).filter(visible);
  const image = document.querySelector(opts.imageSelector);
  const firstTile = tiles[0] || null;
  const tileImage = firstTile ? firstTile.querySelector('img') : null;
  const tileBackground = firstTile
    ? (getComputedStyle(firstTile.querySelector('.rc-image-tile-wrapper') || firstTile)
        .backgroundImage || '')
    : '';
  const bgMatch = /url\((['"]?)(.*?)\1\)/.exec(tileBackground);
  const backgroundUrl = bgMatch ? bgMatch[2] : null;
  const disabled = (el) =>
    el.hasAttribute('disabled') || el.disabled === true
    || el.getAttribute('aria-disabled') === 'true';
  const tileSrcs = tiles.map((tile) => {
    const img = tile.querySelector('img');
    const src = img ? img.getAttribute('src') : null;
    if (src) return src;
    const wrapper = tile.querySelector('.rc-image-tile-wrapper') || tile;
    const background = getComputedStyle(wrapper).backgroundImage || '';
    const m = /url\((['"]?)(.*?)\1\)/.exec(background);
    return m ? m[2] : '';
  });
  return {
    tileCount: tiles.length,
    selected: tiles.map(isSelected),
    verifyLabel: verify ? ((verify.innerText || '').trim()) : null,
    verifyDisabled: verify ? disabled(verify) : null,
    tableClass: table ? table.getAttribute('class') : null,
    imageSrc: image
      ? image.getAttribute('src')
      : (tileImage ? tileImage.getAttribute('src') : backgroundUrl),
    imageSource: image ? 'payload' : (tileImage ? 'tile' : (backgroundUrl ? 'background' : null)),
    tileSrcs: tileSrcs,
    errors: errors.map((el) => (el.innerText || '').replace(/\s+/g, ' ').trim()),
    target: instructions ? ((instructions.innerText || '').replace(/\s+/g, ' ').trim()) : '',
    bodyText: ((document.body && document.body.innerText) || '').replace(/\s+/g, ' ').slice(0, 400),
  };
}
"""


async def read_round_state(frame: Frame) -> dict[str, Any]:
    """Per-tile selection, verify label/disabled, table class, payload image
    src/source, per-tile image srcs, errors, target and body text in one read."""
    return await frame.evaluate(
        _READ_ROUND_STATE_JS,
        {
            "gridTarget": GRID_TARGET,
            "gridTable": GRID_TABLE,
            "tileSelector": TILE,
            "instructionsSelector": INSTRUCTIONS,
            "verifySelector": VERIFY_BUTTON,
            "errorSelector": ERROR_NODES,
            "imageSelector": PAYLOAD_IMAGE,
        },
    )


_READ_TILE_STATES_JS = r"""
(tileSelector) => {
  return Array.from(document.querySelectorAll(tileSelector)).map((tile, index) => {
    const img = tile.querySelector('img');
    const wrapper = tile.querySelector('.rc-image-tile-wrapper') || tile;
    const background = getComputedStyle(wrapper).backgroundImage || '';
    let src = '';
    if (img && img.getAttribute('src')) {
      src = img.getAttribute('src') || '';
    } else {
      const m = /url\((['"]?)(.*?)\1\)/.exec(background);
      src = m ? m[2] : '';
    }
    return {
      index: index,
      src: src,
      dynamicSelected: ((tile.className || '').includes('rc-imageselect-dynamic-selected')),
    };
  });
}
"""


async def read_tile_states(frame: Frame) -> list[dict[str, Any]]:
    """The image url and the dynamic marker of every tile."""
    return await frame.evaluate(_READ_TILE_STATES_JS, TILE)


async def read_tile_state(frame: Frame, index: int) -> dict[str, Any] | None:
    """The same read for one tile, so a click can be registered without a whole
    grid read."""
    for tile in await read_tile_states(frame):
        if tile["index"] == index:
            return tile
    return None


_RESET_DYNAMIC_TILE_JS = r"""
(opts) => {
  const tile = document.querySelectorAll(opts.selector)[opts.index];
  if (tile instanceof HTMLElement) {
    tile.style.cssText = '';
    tile.className = 'rc-imageselect-tile';
  }
}
"""


async def reset_dynamic_tile(frame: Frame, index: int) -> None:
    """Put a dynamic tile back to its plain state (Captain's
    ``resetDynamicTile``). The widget toggles a tile on every click, so a tile
    left marked selected would be toggled off by the next click on it; a dynamic
    tile therefore reads unselected after its click, by design."""
    await frame.evaluate(_RESET_DYNAMIC_TILE_JS, {"selector": TILE, "index": index})


_WIDGET_SNAPSHOT_JS = r"""
(opts) => {
  const visible = (el) =>
    getComputedStyle(el).display !== 'none' && el.getBoundingClientRect().width > 0;
  const verifyEl = document.querySelector(opts.verify);
  return {
    tiles: Array.from(document.querySelectorAll(opts.tile)).map((t) => {
      const img = t.querySelector('img');
      return t.className + (t.style.cssText ? ' {' + t.style.cssText + '}' : '')
        + (img ? ' img:' + (img.complete ? 'loaded' : 'loading') : ' img:none');
    }),
    errors: Array.from(document.querySelectorAll(opts.error))
      .filter(visible).map((e) => (e.textContent || '').trim()),
    button: ((verifyEl && verifyEl.className) || '') + ' '
      + ((verifyEl && verifyEl.textContent) || ''),
  };
}
"""


async def read_widget_snapshot(frame: Frame) -> dict[str, Any]:
    """Diagnostic: every tile's class/style, the visible errors and the verify
    button text, as the widget shows them now."""
    return await frame.evaluate(
        _WIDGET_SNAPSHOT_JS, {"tile": TILE, "error": ERROR_NODES, "verify": VERIFY_BUTTON}
    )


# ── geometry / screenshots ───────────────────────────────────────────────────
async def screenshot_grid(frame: Frame, path: str | None = None) -> bytes:
    """The grid as a PNG: an element screenshot of ``#rc-imageselect-target``
    (the grid lines are part of the image). Falls back to the 4x4 table element.

    On a HiDPI display the bitmap comes back at the device pixel ratio (e.g. 2x
    the CSS size); that is harmless for every method. Clicks use the DOM bounding
    boxes below, not image coordinates, and the per-tile crops split this image on
    fractional boundaries, so a uniform scale cancels out.
    """
    target = frame.locator(GRID_TARGET)
    if await target.count() > 0:
        return await target.screenshot(path=path) if path else await target.screenshot()
    table = frame.locator(GRID_TABLE)
    if await table.count() > 0:
        return await table.screenshot(path=path) if path else await table.screenshot()
    raise RuntimeError("no grid container found in the challenge frame")


async def tile_boxes(frame: Frame) -> list[dict[str, Any]]:
    """The bounding box of every tile, in top-page CSS-pixel coordinates, so the
    caller can drive ``page.mouse`` at them."""
    locator = frame.locator(TILE)
    count = await locator.count()
    boxes: list[dict[str, Any]] = []
    for i in range(count):
        box = await locator.nth(i).bounding_box()
        if box:
            boxes.append(
                {
                    "index": i,
                    "x": box["x"],
                    "y": box["y"],
                    "width": box["width"],
                    "height": box["height"],
                }
            )
    return boxes


async def verify_box(frame: Frame) -> dict[str, float] | None:
    box = await frame.locator(VERIFY_BUTTON).bounding_box()
    return (
        {"x": box["x"], "y": box["y"], "width": box["width"], "height": box["height"]}
        if box
        else None
    )


async def reload_box(frame: Frame) -> dict[str, float] | None:
    box = await frame.locator(RELOAD_BUTTON).bounding_box()
    return (
        {"x": box["x"], "y": box["y"], "width": box["width"], "height": box["height"]}
        if box
        else None
    )


_CLICK_SELECTOR_JS = (
    "(selector) => { const el = document.querySelector(selector); "
    "if (el instanceof HTMLElement) el.click(); }"
)


async def press_verify_dom(frame: Frame) -> None:
    """Press verify by dispatching its click inside the frame (what reaches the
    widget's own handler when a humanised mouse click is ignored)."""
    await frame.evaluate(_CLICK_SELECTOR_JS, VERIFY_BUTTON)


async def press_reload_dom(frame: Frame) -> None:
    await frame.evaluate(_CLICK_SELECTOR_JS, RELOAD_BUTTON)


# ── readiness ────────────────────────────────────────────────────────────────
_GRID_READINESS_JS = r"""
(opts) => {
  const grid = document.querySelector(opts.gridTarget) || document.querySelector(opts.gridTable);
  const tiles = Array.from(document.querySelectorAll(opts.tileSelector));
  let loaded = 0, opaque = 0, empty = 0;
  for (const tile of tiles) {
    const img = tile.querySelector('img');
    const wrapper = tile.querySelector('.rc-image-tile-wrapper') || tile;
    const style = getComputedStyle(wrapper);
    const background = style.backgroundImage || '';
    const imgSrc = img ? img.getAttribute('src') : null;
    const hasImage = (img && imgSrc)
      ? (img.complete === true && (img.naturalWidth || 0) > 0)
      : /url\(/.test(background);
    if (!hasImage) { empty += 1; continue; }
    loaded += 1;
    if (Number(style.opacity || '1') >= 0.99) opaque += 1;
  }
  const animations = typeof document.getAnimations === 'function' ? document.getAnimations() : [];
  const animating = animations.filter((a) => {
    const effect = a.effect;
    const target = effect ? (effect.target || null) : null;
    return !!target && !!grid && grid.contains(target);
  }).length;
  return {
    tileCount: tiles.length, loadedTiles: loaded, opaqueTiles: opaque,
    emptyTiles: empty, animating: animating,
  };
}
"""


def grid_is_ready(readiness: dict[str, int]) -> bool:
    """Pure readiness rule (Captain's ``gridIsReady``): every tile has a decoded,
    opaque image and none is empty. A running animation does not block (dynamic
    tiles animate for as long as they are on screen)."""
    return (
        readiness.get("tileCount", 0) > 0
        and readiness.get("emptyTiles", 1) == 0
        and readiness.get("loadedTiles") == readiness.get("tileCount")
        and readiness.get("opaqueTiles") == readiness.get("tileCount")
    )


async def read_grid_readiness(frame: Frame) -> dict[str, int]:
    return await frame.evaluate(
        _GRID_READINESS_JS,
        {"gridTarget": GRID_TARGET, "gridTable": GRID_TABLE, "tileSelector": TILE},
    )


async def wait_for_grid_ready(frame: Frame, timeout_ms: float = 4000) -> bool:
    """Wait until every tile is decoded and opaque, so a crop cannot catch a
    fading tile. Returns False when the wait runs out; the caller crops anyway,
    because a late crop beats no answer."""
    deadline = time.monotonic() + timeout_ms / 1000.0
    while True:
        try:
            readiness = await read_grid_readiness(frame)
        except Exception:
            readiness = None
        if readiness and grid_is_ready(readiness):
            return True
        if time.monotonic() >= deadline:
            return False
        await asyncio.sleep(0.15)


# ── classification helpers ───────────────────────────────────────────────────
def button_kind(label: str | None) -> str:
    """Which button the widget is offering, from its label (Captain's
    ``buttonKind``): 'verify', 'next', 'skip' or 'unknown'."""
    if not label:
        return "unknown"
    text = label.lower()
    if re.search(r"verify|verificar|verifizieren|vérifier", text):
        return "verify"
    if re.search(r"next|próxim|proximo|weiter|suivant", text):
        return "next"
    if re.search(r"skip|pular|überspringen|ignorer", text):
        return "skip"
    return "unknown"


def is_dynamic_challenge(target: str, tile_count: int) -> bool:
    """Captain's ``isDynamicChallenge``: only a 3x3 grid whose instruction says
    'none left' is the dynamic variant; a 4x4 challenge is single-pass whatever
    its text says."""
    return tile_count <= 9 and bool(DYNAMIC_TARGET.search(target or ""))


def hash_image_src(src: str | None) -> str | None:
    """A short sha256 prefix of an image src, used only to tell whether the
    widget replaced the image. The src itself is never stored."""
    if not src:
        return None
    return hashlib.sha256(src.encode("utf-8")).hexdigest()[:8]
