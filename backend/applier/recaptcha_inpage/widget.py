"""What the widget's own XHR responses and visible text say (Python port of
Captain's ``widget.ts`` and ``press.ts``).

The server verdict is read from the widget's ``userverify`` response, not
inferred — it is the top-priority verdict source. The press/text classification
is the DOM fallback used when no server verdict was seen.

Response bodies are an XSSI prefix ``)]}'``, a newline, then a JSON array:

* ``reload``     -> ``["rresp", blob, null, 120, ["pmeta", ...], type, ...]``
* ``userverify`` -> ``["uvresp", token-or-blob, 0|1, ..., [7] = next rresp on reject]``

The token/blob strings are never returned, stored or logged. Positions are what
one recorded Captain run showed; anything else yields nulls.
"""

from __future__ import annotations

import asyncio
import json
import re
from typing import Any

from playwright.async_api import Page, Response

# ── pure response parsing ────────────────────────────────────────────────────
_XSSI = re.compile(r"^\)\]\}'\s*")


def _json(body: str) -> Any:
    try:
        return json.loads(_XSSI.sub("", body))
    except Exception:
        return None


def _str(v: Any) -> str | None:
    return v if isinstance(v, str) else None


def _num(v: Any) -> float | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        f = float(v)
        if f == f and f not in (float("inf"), float("-inf")):
            return f
    return None


_EMPTY: dict[str, Any] = {
    "challengeType": None,
    "objectIds": [],
    "rows": None,
    "cols": None,
    "label": None,
    "extra": None,
    "verdict": None,
}


def _from_rresp(r: Any) -> dict[str, Any] | None:
    """An rresp array to its metadata; None when it is not one."""
    if not isinstance(r, list) or (not r) or r[0] != "rresp":
        return None
    pmeta = r[4] if len(r) > 4 and isinstance(r[4], list) and r[4] and r[4][0] == "pmeta" else None
    out: dict[str, Any] = {
        "challengeType": _str(r[5]) if len(r) > 5 else None,
        "objectIds": [],
        "rows": None,
        "cols": None,
        "label": None,
        "extra": None,
    }
    if not pmeta:
        return out
    out["extra"] = pmeta[3] if len(pmeta) > 3 else None
    steps = (
        pmeta[5][0]
        if len(pmeta) > 5
        and isinstance(pmeta[5], list)
        and pmeta[5]
        and isinstance(pmeta[5][0], list)
        else None
    )
    if len(pmeta) > 1 and isinstance(pmeta[1], list):
        first = pmeta[1]
        entries = [pmeta[1]]
    elif steps and isinstance(steps[0], list):
        first = steps[0]
        entries = steps
    else:
        first = None
        entries = steps or []
    object_ids = []
    for e in entries:
        if isinstance(e, list) and e and isinstance(e[0], str):
            object_ids.append(e[0])
    out["objectIds"] = object_ids
    if first:
        out["rows"] = _num(first[3]) if len(first) > 3 else None
        out["cols"] = _num(first[4]) if len(first) > 4 else None
        out["label"] = _str(first[6]) if len(first) > 6 else None
    return out


def parse_widget_response(kind: str, body: str) -> dict[str, Any]:
    """Parse a ``reload`` or ``userverify`` body. Returns the metadata dict with
    a ``verdict`` of 1 (accepted), 0 (rejected) or None."""
    try:
        r = _json(body)
        if not isinstance(r, list):
            return dict(_EMPTY)
        if kind == "reload":
            meta = _from_rresp(r) or {}
            return {**_EMPTY, **meta}
        if kind == "userverify" and r and r[0] == "uvresp":
            embedded = (
                _json(r[7])
                if len(r) > 7 and isinstance(r[7], str)
                else (r[7] if len(r) > 7 else None)
            )
            meta = _from_rresp(embedded) or {}
            rv = r[2] if len(r) > 2 else None
            # bool is an int subclass, so guard it: ``True in (0, 1)`` is True.
            verdict = (
                rv if isinstance(rv, int) and not isinstance(rv, bool) and rv in (0, 1) else None
            )
            return {**_EMPTY, **meta, "verdict": verdict}
        return dict(_EMPTY)
    except Exception:
        return dict(_EMPTY)


# ── pure press / text classification (press.ts) ──────────────────────────────
# "Please try again." carries a full stop so the blocked message "Please try
# again later." is not read as a rejection.
_REJECTIONS = [
    re.compile(r"please try again\s*\.", re.IGNORECASE),
    re.compile(r"select all matching images", re.IGNORECASE),
    re.compile(r"select around the object", re.IGNORECASE),
]
_MORE_IMAGES = re.compile(r"also check the new images", re.IGNORECASE)


def local_rejection(errors: list[str]) -> bool:
    """True when the visible errors reject the challenge on the page without
    asking the server."""
    return any(any(p.search(e) for p in _REJECTIONS) for e in errors)


def wait_for_new_images(errors: list[str]) -> bool:
    """True when the widget refused a press until the new images have been seen."""
    return any(_MORE_IMAGES.search(e) for e in errors)


def _same_text(before: str, after: str | None) -> bool:
    if after is None:
        return False
    norm = lambda v: re.sub(r"\s+", " ", v).strip()  # noqa: E731
    return norm(before) == norm(after)


def classify_press(evidence: dict[str, Any]) -> str:
    """Classify what a verify press achieved from what the widget shows after
    (Captain's ``classifyPress``). Returns 'solved', 'rejection',
    'continuation', 'sequence-advance' or 'unknown'."""
    if not evidence.get("framePresent"):
        return "solved"

    errors = evidence.get("errors") or []
    if any(any(p.search(e) for p in _REJECTIONS) for e in errors):
        return "rejection"

    if any(_MORE_IMAGES.search(e) for e in errors):
        same_challenge = (
            _same_text(evidence.get("targetBefore", ""), evidence.get("targetAfter"))
            and evidence.get("imageHashBefore") is not None
            and evidence.get("imageHashBefore") == evidence.get("imageHashAfter")
        )
        return "continuation" if same_challenge else "rejection"

    if len(errors) == 0:
        before = evidence.get("imageHashBefore")
        after = evidence.get("imageHashAfter")
        image_changed = before is not None and after is not None and before != after
        # A 4x4 sequence advances to its next image with no error at all.
        return "sequence-advance" if image_changed else "unknown"

    return "unknown"


# ── impure response watcher (watchWidget) ────────────────────────────────────
_ENDPOINT = re.compile(
    r"/recaptcha/(?:api2|enterprise)/(reload|userverify|replaceimage|payload)(?:\?|$)"
)


class WidgetWatch:
    """One page response listener. Keeps only the latest values. Call
    ``dispose()`` on teardown; the page session belongs to the caller.

    Phase 1 reads the ``userverify`` verdict and the ``reload`` metadata
    (challenge type). Payload image capture from the TS is **not** ported: the
    positional method screenshots the rendered grid instead of fetching the
    payload image, so there is nothing to cache.
    """

    def __init__(self, page: Page) -> None:
        self._page = page
        self.verdict: int | None = None  # latest userverify verdict; reset before a press
        self.meta: dict[str, Any] | None = None  # latest reload/rejection metadata
        self._tasks: set[asyncio.Task] = set()
        page.on("response", self._on_response)

    def _on_response(self, response: Response) -> None:
        if not _ENDPOINT.search(response.url):
            return
        task = asyncio.ensure_future(self._handle(response))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _handle(self, response: Response) -> None:
        kind_match = _ENDPOINT.search(response.url)
        if not kind_match:
            return
        kind = kind_match.group(1)
        if kind in ("payload", "replaceimage"):
            return
        try:
            body = await response.body()
        except Exception:
            return
        parsed = parse_widget_response(kind, body.decode("utf-8", errors="replace"))
        if kind == "userverify":
            self.verdict = parsed["verdict"]
        if parsed["challengeType"] is not None or parsed["objectIds"]:
            meta = dict(parsed)
            meta.pop("verdict", None)
            self.meta = meta

    async def idle(self) -> None:
        """Resolve once every response body read scheduled so far has finished."""
        while self._tasks:
            pending = list(self._tasks)
            await asyncio.gather(*pending, return_exceptions=True)
            # Not left to the done callbacks: gather returns at once for tasks that have
            # finished, so those would never run and this loop would hold the whole app.
            self._tasks.difference_update(pending)

    def dispose(self) -> None:
        try:
            self._page.remove_listener("response", self._on_response)
        except Exception:
            pass


def watch_widget(page: Page) -> WidgetWatch:
    return WidgetWatch(page)
