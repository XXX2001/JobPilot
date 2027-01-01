"""Frame-aware DOM snapshots and semantic freshness checks.

Adapted from browser-use/jev-ultrafast, jev_ultrafast/browser.py (MIT License).
https://github.com/browser-use/jev-ultrafast
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import unicodedata
from collections.abc import Iterable
from pathlib import Path

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Frame, Page

from backend.applier import site_policy

from .page_types import Action, FrameState, Snapshot, Upload, Viewport

SUBMIT_PATTERN = re.compile(
    r"submit|send|apply|envoyer|postuler|soumettre|finish|complete|terminer|bewerben|absenden|"
    r"einreichen|abschicken|postule|postulez|candidater|valider|déposer|transmettre|confirm|"
    r"enviar|invia|verzenden|solliciteren",
    re.IGNORECASE,
)
ADVANCE_PATTERN = re.compile(
    r"^[^\w]*(?:next|continue|suivant|continuer|weiter|review|save and continue|étape suivante)"
    r"[^\w]*$",
    re.IGNORECASE,
)
LABEL_CHARS = 100
MAX_SELECT_OPTIONS = 60
MAX_ACTIONS = 250
# Page text kept per frame; longer text is cut and flagged as text_cut.
PAGE_TEXT_LIMIT = 40_000

# What marks a text box that is there to catch robots (no person sees or fills it).
TRAP_WORDS = (r"\b(?:for robots|robots? only|if you(?:'re| are) (?:a )?human|honey ?pot|beecatcher|"
              r"leave (?:this (?:field |box )?|it )?(?:blank|empty)(?! if)|"
              r"(?:laisser?|laissez) (?:ce champ |cette case )?vide(?! si)|"
              r"(?:dieses )?feld (?:bitte )?(?:frei|leer) ?lassen)\b")
_READ_STATE = Path(__file__).with_name("snapshot.js").read_text()
_LIMITS = {
    "submit_pattern": SUBMIT_PATTERN.pattern,
    "trap": TRAP_WORDS,
    "label_chars": LABEL_CHARS,
    "nearby_chars": 200,
    "max_select_options": MAX_SELECT_OPTIONS,
    "max_actions": MAX_ACTIONS,
    "text_chars": PAGE_TEXT_LIMIT,
}
def _limits(frame: Frame, lists=None) -> dict:
    """The limits for one frame, with whether it is read by its dialog."""
    return {**_LIMITS, "byDialog": site_policy.by_dialog(frame), "lists": lists}


_MARKER = f"limits => {{ const state=({_READ_STATE})(limits); return state?.marker ?? null; }}"


class StalePage(ValueError):
    """A decision no longer refers to the observed page."""


def match_option(options: list[str], value: str) -> int | None:
    """Index of the one option equal to value, exactly or else without case, accents, separators."""
    if not value.strip():
        return None

    def normalise(text: str):
        text = "".join(c for c in unicodedata.normalize("NFKD", text)
                       if not unicodedata.combining(c)).casefold()
        text = "".join("-" if unicodedata.category(c) == "Pd" else c for c in text)
        return re.sub(r"(?<=\w)(?:[\s_\-'’‘;:()/]|[.,](?!\d))+(?=\w)", " ", text).strip()

    for candidate, labels in ((value, options),
                              (normalise(value), [normalise(o) for o in options])):
        matches = [i for i, label in enumerate(labels) if label == candidate]
        if matches:
            return matches[0] if len(matches) == 1 else None
    return None


async def _frame_viewport(
    frame: Frame, state: FrameState, parent: Viewport | None,
) -> Viewport | None:
    """Map frame-local points to the top page and intersect ancestor viewports."""
    if parent is None:
        return None
    host = await frame.frame_element()
    try:
        # Playwright already accumulates offsets through all enclosing frames.
        box = await host.bounding_box()
        metrics = await host.evaluate(
            """e => ({left:e.clientLeft+parseFloat(getComputedStyle(e).paddingLeft),
                top:e.clientTop+parseFloat(getComputedStyle(e).paddingTop),
                width:e.offsetWidth,height:e.offsetHeight,
                clip:window.__jobpilotHarness.ancestorClip(e)})"""
        )
    finally:
        await host.dispose()
    if not box or not metrics["width"] or not metrics["height"]:
        return None
    sx, sy = box["width"] / metrics["width"], box["height"] / metrics["height"]
    x, y = box["x"] + metrics["left"] * sx, box["y"] + metrics["top"] * sy
    left, top, right, bottom = parent["clip"]
    clip = metrics["clip"]
    left = max(left, parent["x"] + clip["left"] * parent["sx"])
    top = max(top, parent["y"] + clip["top"] * parent["sy"])
    right = min(right, parent["x"] + clip["right"] * parent["sx"])
    bottom = min(bottom, parent["y"] + clip["bottom"] * parent["sy"])
    return {
        "x": x,
        "y": y,
        "sx": sx,
        "sy": sy,
        "clip": (
            max(left, x),
            max(top, y),
            min(right, x + state["w"] * sx),
            min(bottom, y + state["h"] * sy),
        ),
    }


def _in_viewport(viewport: Viewport | None, x: float, y: float):
    if viewport is None:
        return False
    left, top, right, bottom = viewport["clip"]
    return (
        left <= viewport["x"] + x * viewport["sx"] < right
        and top <= viewport["y"] + y * viewport["sy"] < bottom
    )


def _box(viewport: Viewport | None, rect, clip=None):
    if viewport is None:
        return None
    left, top, right, bottom = viewport["clip"]
    x, y, sx, sy = (viewport[k] for k in ("x", "y", "sx", "sy"))
    if clip:
        left, top = max(left, x + clip["left"] * sx), max(top, y + clip["top"] * sy)
        right = min(right, x + clip["right"] * sx)
        bottom = min(bottom, y + clip["bottom"] * sy)
    left, top = max(left, x + rect["x"] * sx), max(top, y + rect["y"] * sy)
    right = min(right, x + (rect["x"] + rect["w"]) * sx)
    bottom = min(bottom, y + (rect["y"] + rect["h"]) * sy)
    return [left, top, right - left, bottom - top] if right > left and bottom > top else None


def _select_actions(state, values):
    items = list(state["actions"])
    for node, remaining in state["more_options"].items():
        listed = [a for a in items if a.get("node") == int(node) and a["kind"] == "select"]
        if not listed:
            continue
        offered = listed + remaining["offered"]
        # A selected or disabled option with the same text makes a match ambiguous.
        labels = [a["option_label"] for a in offered] + remaining["others"]
        matches = {match_option(labels, value) for value in values}
        extra = [a for i, a in enumerate(offered) if i >= len(listed) and i in matches]
        end = max(i for i, a in enumerate(items) if a.get("node") == int(node)) + 1
        items[end:end] = extra
    return items


async def _uncovered(frame_refs, viewports, candidates):
    allowed = [True] * len(candidates)
    for frame in frame_refs[1:]:
        parent = viewports.get(frame.parent_frame)
        if parent is None:
            continue
        points, indices = [], []
        for i, (item, index) in enumerate(candidates):
            ancestor = frame_refs[index]
            while ancestor is not None and ancestor != frame:
                ancestor = ancestor.parent_frame
            if ancestor is None:
                continue
            viewport = viewports[frame_refs[index]]
            point = item["point"]
            points.append({
                "x": (viewport["x"] + point["x"] * viewport["sx"] - parent["x"]) / parent["sx"],
                "y": (viewport["y"] + point["y"] * viewport["sy"] - parent["y"]) / parent["sy"],
            })
            indices.append(i)
        if not points:
            continue
        host = None
        try:
            host = await frame.frame_element()
            hits = await host.evaluate(
                """(e, points) => {
                  const c=window.__jobpilotHarness, clip=c?.ancestorClip(e);
                  return points.map(({x,y})=>!!(c?.visible(e) && x>=clip.left && x<clip.right &&
                    y>=clip.top && y<clip.bottom && c.hitTest(e,x,y)));
                }""", points,
            )
        except PlaywrightError:
            hits = [False] * len(points)
        finally:
            if host is not None:
                await host.dispose()
        for i, hit in zip(indices, hits):
            allowed[i] &= hit
    return allowed


async def observe(
    page: Page, values: Iterable[str] = (), lists: bool | None = None,
) -> Snapshot:
    """Merge frames in page.frames order; None marks an unavailable frame.

    ``_frame_refs`` retains the actual frames so a replacement cannot inherit an
    old index. Each entry in ``frames`` holds that frame's page key and guards.
    ``lists``: whether search boxes of a list are told apart; None keeps the last reading.
    ``values`` are stored facts: an option equal to one is offered beyond the 60 first.
    ``box`` and ``private_boxes`` (password and code inputs) are in CSS pixels of a
    viewport screenshot. ``covered`` lists on-screen fields that
    something hides or that did not react to a click; they are not in ``actions``.
    ``omitted`` lists the fields left out because the page has too many controls.
    ``beyond`` lists the fields that the page requires or refuses and that cannot be operated
    where they stand now: most stand outside the visible part.
    """
    main, frame_refs = None, []
    for _ in range(10):
        frame_refs = list(page.frames)
        try:
            main = await frame_refs[0].evaluate(
                _READ_STATE, _limits(frame_refs[0], lists)) if frame_refs else None
        except PlaywrightError:
            main = None
        if main is not None:
            break
        await asyncio.sleep(0.02)
    else:
        raise StalePage("Main frame unavailable during observation. Observe again.")

    frames, actions, uploads, controls = [], [], [], {}
    covered, private_boxes, candidates, omitted, beyond = [], [], [], [], []
    values = tuple(values)
    viewport: Viewport | None
    viewports: dict[Frame | None, Viewport | None] = {}
    for index, frame in enumerate(frame_refs):
        try:
            state = main if index == 0 else await frame.evaluate(
                _READ_STATE, _limits(frame, lists))
        except PlaywrightError:
            state = None
        frames.append(state)
        if state is None:
            continue
        if index == 0:
            viewport = {"x": 0, "y": 0, "sx": 1, "sy": 1, "clip": (0, 0, main["w"], main["h"])}
        else:
            try:
                viewport = await _frame_viewport(frame, state, viewports.get(frame.parent_frame))
            except PlaywrightError:
                viewport = None
        viewports[frame] = viewport
        covered.extend({**item, "frame": index} for item in state["covered"])
        omitted.extend({**item, "frame": index} for item in state["omitted"])
        if viewport is not None:  # A frame that nobody sees asks nothing.
            beyond.extend({**item, "frame": index} for item in state["beyond"])
        for rect in state["private"]:
            box = _box(viewport, rect)
            if box:
                private_boxes.append(box)
        for item in _select_actions(state, values):
            if item["kind"] in {"scroll", "wait"}:
                points = item.get("points", [{"x": state["w"] / 2, "y": state["h"] / 2}])
                if item["kind"] == "wait" or any(
                    _in_viewport(viewport, point["x"], point["y"]) for point in points
                ):
                    known = controls.get(item["id"])
                    if known is None or item.get("rank", 0) < known.get("rank", 0):
                        controls[item["id"]] = {**item, "frame": index}
                continue
            point = item["point"]
            if not _in_viewport(viewport, point["x"], point["y"]):
                if viewport is not None and item["required"] and not state["narrowed"]:
                    beyond.append({**item, "frame": index})
                continue
            candidates.append((item, index))
        for item in state["uploads"]:
            uploads.append(
                {**item, "id": f"u{len(uploads) + 1}", "frame": index, "kind": "upload"})
    allowed = await _uncovered(frame_refs, viewports, candidates)
    covered_nodes = {(item["frame"], item["node"]) for item in covered}
    listed = set()
    for (item, index), hit in zip(candidates, allowed):
        is_field = item["kind"] in {"fill", "select"} or item["role"] in {
            "radio", "checkbox", "switch", "combobox", "textbox", "searchbox", "spinbutton",
        }
        if not hit:
            if is_field and (index, item["node"]) not in covered_nodes:
                covered.append({"node": item["node"], "frame": index,
                                "label": (item["full_label"] or item["label"])[:LABEL_CHARS],
                                "required": item["required"]})
                covered_nodes.add((index, item["node"]))
            continue
        if len(actions) < MAX_ACTIONS:
            final = {k: v for k, v in item.items() if k not in {"point", "clip"}}
            final.update(id=f"e{len(actions) + 1}", frame=index,
                         box=_box(viewports[frame_refs[index]], item["rect"], item["clip"]))
            actions.append(final)
            listed.add((index, item["node"]))
        elif is_field and (index, item["node"]) not in listed:
            omitted.append({"node": item["node"], "frame": index,
                            "label": item["full_label"] or item["label"]})
            listed.add((index, item["node"]))
    # Retain operation IDs, choosing the best-ranked target that can scroll each way.
    actions.extend(item for item in controls.values() if item["kind"] == "scroll")
    if "wait" in controls:
        actions.append(controls["wait"])
    content = [
        {key: state[key] for key in ("url", "text", "text_cut", "actions", "uploads", "scroll")}
        if state
        else None
        for state in frames
    ]
    return {
        "url": page.url,
        "title": main["title"],
        "text": "\n".join(state["text"] for state in frames if state),
        "text_cut": any(state.get("text_cut") for state in frames if state),
        "actions": actions,
        "uploads": uploads,
        "covered": covered,
        "omitted": omitted,
        "beyond": beyond,
        "private_boxes": private_boxes,
        "fingerprint": hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest(),
        "frames": frames,
        "_frame_refs": frame_refs,
    }


async def fresh(page: Page, snap: Snapshot, action: Action | Upload | None = None) -> bool:
    """Use scoped click/select guards; typing and completion compare every frame."""
    frames = list(page.frames)
    if frames != snap["_frame_refs"]:
        return False
    try:
        if action is not None and (action["kind"] == "click" or action["kind"] == "select"
                                   or action["kind"] == "upload"):
            node, index = action["node"], action["frame"]
            state = snap["frames"][index]
            if state is None or state["guards"].get(str(node)) is None:
                return False
            current = await frames[index].evaluate(
                """([node, upload]) => {
                  const c=window.__jobpilotHarness;
                  if (!c) return null;
                  return [c.pageKey(),c.guard(c.nodes.get(node),upload)];
                }""",
                [node, action["kind"] == "upload"],
            )
            return current == [state["page_key"], state["guards"][str(node)]]
        for frame, state in zip(frames, snap["frames"]):
            marker = await frame.evaluate(_MARKER, _limits(frame))
            if marker != (state["marker"] if state else None):
                return False
        return True
    except PlaywrightError:
        return False
