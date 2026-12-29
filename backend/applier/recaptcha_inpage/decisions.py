"""Decision-model client (Python port of Captain's ``core/model/decisions.ts``).

One call == one POST carrying the grid image(s) and a map of named questions; a
decision model answers each question in a single forward pass (a probability for
a ``noul`` question) and generates no tokens.

This port speaks only the OpenRouter-compatible **Decisions API v1**
(``POST {model_url}/api/v1/decisions``), which is the multi-vendor standard and
the format a local open-weights server (such as the d1-2B box) speaks. Liquid's
own ``/decisions/v1/systemone`` format from the TypeScript original is **not**
ported: JobPilot talks to a local server.

The module is self-contained and pure except for the one HTTP call. The httpx
client is swappable through ``http_client_factory`` so tests can inject an
``httpx.MockTransport`` with no live network.

Image upscaling (``at_least_min_side``) is ported: before a request every image
is scaled up so its short side reaches ``MIN_SIDE`` px. The model was benchmarked
on images at that scale, so a ~100 px per-tile crop sent raw would be out of
distribution. Scaling needs Pillow; when Pillow is missing the image is sent
unchanged rather than failing the call.
"""

from __future__ import annotations

import asyncio
import base64
import random
import time
from typing import Any, Callable

import httpx

# The model server the d1 benchmarks ran against was keyed on this UA. It is a
# generic client name and carries no user data.
USER_AGENT = "captain/0.1 (research)"

# How much of an error body is kept in a raised message.
_BODY_LIMIT = 600

# The short side an image is scaled up to before a request (Captain's MIN_SIDE).
# reCAPTCHA tiles are ~100 px; the model was benchmarked on images at this scale.
MIN_SIDE = 300


class DecisionError(Exception):
    """A decision-API failure. ``retryable`` mirrors Captain's AppError flag:
    a deterministic fault (a 4xx other than 408/429, a malformed payload) fails
    on the first attempt; a transient one (timeout, connection reset, 408/429,
    5xx) is retried."""

    def __init__(self, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.retryable = retryable


# ── image helpers ────────────────────────────────────────────────────────────
def _mime_of(buffer: bytes) -> str:
    """Sniff PNG or JPEG from the magic bytes, as Captain's ``mimeOf`` does."""
    if (
        len(buffer) > 8
        and buffer[0] == 0x89
        and buffer[1] == 0x50
        and buffer[2] == 0x4E
        and buffer[3] == 0x47
    ):
        return "image/png"
    if len(buffer) > 3 and buffer[0] == 0xFF and buffer[1] == 0xD8 and buffer[2] == 0xFF:
        return "image/jpeg"
    raise DecisionError("unsupported image buffer: expected PNG or JPEG", retryable=False)


def to_data_url(buffer: bytes, mime: str | None = None) -> str:
    """Build the ``data:`` URL the API expects. The prefix is ours, not the
    caller's (Captain's ``toDataUrl``)."""
    kind = mime or _mime_of(buffer)
    return "data:" + kind + ";base64," + base64.b64encode(buffer).decode("ascii")


def _as_data_url(image: bytes | str) -> str:
    """A caller image is either raw PNG/JPEG bytes or an already-formed data
    URL string. A bare string is trusted to be a data URL already."""
    if isinstance(image, bytes):
        return to_data_url(image)
    if isinstance(image, str):
        return image
    raise DecisionError("image must be bytes or a data URL string", retryable=False)


def at_least_min_side(image: bytes | str, *, min_side: int = MIN_SIDE) -> str:
    """Return a data URL whose short side is at least ``min_side`` px, scaling
    up with Pillow when needed (Captain's ``atLeastMinSide``).

    An image already large enough is returned unchanged. A non-image string, a
    buffer Pillow cannot read, or a missing Pillow all return the input as a data
    URL without scaling, so the call never fails here — it would only lose the
    benefit of scaling.
    """
    data_url = _as_data_url(image)
    comma = data_url.find(",")
    if comma == -1 or not data_url.startswith("data:"):
        return data_url
    try:
        import io

        from PIL import Image

        raw = base64.b64decode(data_url[comma + 1 :])
        im = Image.open(io.BytesIO(raw))
        im.load()
    except Exception:
        return data_url
    width, height = im.size
    short = min(width, height)
    if short == 0 or short >= min_side:
        return data_url
    scale = min_side / short
    resized = im.resize((round(width * scale), round(height * scale)), Image.Resampling.LANCZOS)
    buffer = io.BytesIO()
    resized.save(buffer, format="PNG")
    return to_data_url(buffer.getvalue(), "image/png")


# ── request body ─────────────────────────────────────────────────────────────
def request_body(
    model: str,
    state_images: list[bytes | str],
    questions: dict[str, Any],
    state: Any = None,
) -> dict[str, Any]:
    """The Decisions v1 request body (Captain's ``requestBody`` non-Liquid path).

    The images go in a ``state`` array as ``image_url`` parts (the one placement
    every provider reads), with the caller's ``state`` appended after them as a
    string. A ``boxes`` question is rewritten to the wire ``{"type":"box"}``;
    every other question passes through unchanged.
    """
    parts: list[Any] = [
        {"type": "image_url", "image_url": {"url": _as_data_url(img)}} for img in state_images
    ]
    if state is not None:
        parts.append(state if isinstance(state, str) else _json_dump(state))

    wire_questions: dict[str, Any] = {}
    for name, q in questions.items():
        if isinstance(q, dict) and q.get("type") == "boxes":
            wire_questions[name] = {"type": "box", "instructions": q.get("instructions", "")}
        else:
            wire_questions[name] = q
    return {"model": model, "state": parts if parts else "", "questions": wire_questions}


def _json_dump(value: Any) -> str:
    import json

    return json.dumps(value)


# ── answer parsing ───────────────────────────────────────────────────────────
def _num(value: Any) -> float | None:
    if isinstance(value, bool):  # bool is an int subclass; never a probability
        return None
    if isinstance(value, (int, float)):
        f = float(value)
        if f == f and f not in (float("inf"), float("-inf")):  # finite, not NaN
            return f
    return None


def parse_answer(raw: Any) -> dict[str, Any]:
    """Parse one answer object (Captain's ``parseAnswer``).

    A ``noul`` probability is the only thing Phase 1 consumes, but a ``box`` /
    ``boxes`` answer is parsed faithfully too. Raises ``DecisionError`` on a
    payload that is neither (non-retryable: re-sending will not fix it).
    """
    if raw is None or not isinstance(raw, dict):
        raise DecisionError("malformed answer payload", retryable=False)

    noul = _num(raw.get("noul"))
    if noul is not None:
        return {"type": "noul", "noul": noul}

    box = raw.get("box")
    if isinstance(box, dict):
        _conf = _num(raw.get("confidence"))
        confidence = 1.0 if _conf is None else _conf
        return {
            "type": "boxes",
            "boxes": [
                {
                    "top": _num(box.get("top")) or 0.0,
                    "bottom": _num(box.get("bottom")) or 0.0,
                    "left": _num(box.get("left")) or 0.0,
                    "right": _num(box.get("right")) or 0.0,
                    "found": confidence,
                    "confidence": confidence,
                }
            ],
            "count": 1,
            "at_least": False,
            "presence": [confidence],
        }

    boxes = raw.get("boxes")
    if isinstance(boxes, list):
        out = []
        for entry in boxes:
            b = entry if isinstance(entry, dict) else {}
            box_val = b.get("box")
            rect = box_val if isinstance(box_val, dict) else {}
            out.append(
                {
                    "top": _num(rect.get("top")) or 0.0,
                    "bottom": _num(rect.get("bottom")) or 0.0,
                    "left": _num(rect.get("left")) or 0.0,
                    "right": _num(rect.get("right")) or 0.0,
                    "found": _num(b.get("found")) or 0.0,
                    "confidence": _num(b.get("confidence")) or 0.0,
                }
            )
        presence = (
            [_num(p) or 0.0 for p in raw.get("presence", [])]
            if isinstance(raw.get("presence"), list)
            else []
        )
        _count = _num(raw.get("count"))
        return {
            "type": "boxes",
            "boxes": out,
            "count": float(len(out)) if _count is None else _count,
            "at_least": raw.get("at_least") is True,
            "presence": presence,
        }

    raise DecisionError("unrecognised answer payload", retryable=False)


def noul_of(answers: dict[str, Any], key: str) -> float | None:
    """The probability of yes for a ``noul`` answer, or ``None`` when absent
    (dropped as a refusal, or never returned). Captain's ``noulOf``."""
    answer = answers.get(key)
    if not answer:
        return None
    return answer.get("noul") if "noul" in answer else None


def boxes_question(instructions: str, max: int | None = None) -> dict[str, Any]:
    """A ``boxes`` question (Captain's ``boxes``). ``request_body`` rewrites it to
    the wire ``{"type":"box"}``; ``max`` is advisory and not sent on the wire."""
    q: dict[str, Any] = {"type": "boxes", "instructions": instructions}
    if max is not None:
        q["max"] = max
    return q


def boxes_of(answers: dict[str, Any], key: str) -> list[dict[str, Any]]:
    """The regions of a ``boxes`` answer, each ``{top,bottom,left,right,...}`` as
    fractions of the image, or ``[]`` when the key is absent or not a box answer."""
    answer = answers.get(key)
    if answer and answer.get("type") == "boxes" and isinstance(answer.get("boxes"), list):
        return answer["boxes"]
    return []


# ── one round-trip + retry ───────────────────────────────────────────────────
def _endpoint(model_url: str) -> str:
    return model_url.rstrip("/") + "/api/v1/decisions"


async def _once(
    client: httpx.AsyncClient,
    url: str,
    body: dict[str, Any],
    api_key: str,
    timeout_s: float,
) -> dict[str, Any]:
    headers = {"content-type": "application/json", "user-agent": USER_AGENT}
    if api_key:
        headers["authorization"] = "Bearer " + api_key
    try:
        response = await client.post(url, json=body, headers=headers, timeout=timeout_s)
    except httpx.TimeoutException as exc:
        raise DecisionError(
            f"model api request timed out after {timeout_s} s", retryable=True
        ) from exc
    except httpx.HTTPError as exc:
        raise DecisionError(f"model api request failed: {exc}", retryable=True) from exc

    if response.status_code >= 400:
        snippet = (response.text or "")[:_BODY_LIMIT].replace("\n", " ").strip()
        retryable = response.status_code in (408, 429) or response.status_code >= 500
        raise DecisionError(
            f"model api {response.status_code}" + (f": {snippet}" if snippet else ""),
            retryable=retryable,
        )

    try:
        payload = response.json()
    except Exception as exc:  # a 200 carrying a non-JSON body (e.g. an HTML error page)
        raise DecisionError(f"model api returned a non-JSON body: {exc}", retryable=True) from exc
    # A valid-JSON but non-object body (list / null) yields no answers, matching
    # the TS, where reading ``.answers`` off a non-object is simply undefined.
    raw_answers = (payload.get("answers") if isinstance(payload, dict) else None) or {}
    answers: dict[str, Any] = {}
    for name, raw in raw_answers.items():
        # A refused question (Decisions v1 {"type":"refusal"}) is left out, so
        # callers see it as unanswered.
        if isinstance(raw, dict) and raw.get("type") == "refusal":
            continue
        answers[name] = parse_answer(raw)
    usage = (payload.get("usage") if isinstance(payload, dict) else None) or {}
    return {"answers": answers, "usage": usage}


async def decide(
    model_url: str,
    model: str,
    state_images: list[bytes | str],
    questions: dict[str, Any],
    *,
    api_key: str = "",
    timeout_s: float = 30.0,
    http_client_factory: Callable[[], httpx.AsyncClient] | None = None,
    attempts: int = 3,
    backoff_base_s: float = 0.5,
    state: Any = None,
) -> dict[str, Any]:
    """POST one Decisions v1 request, retrying 408 / 429 / 5xx and transport
    faults. Returns ``{"answers": {name: answer}, "usage": {...},
    "latency_ms": float, "attempts": int}``.

    ``timeout_s`` is the per-attempt timeout; the default is 30 s because d1's
    first GPU inference is slow. ``http_client_factory`` lets a test inject an
    ``httpx.AsyncClient`` wired to a ``MockTransport``; when omitted a client is
    created and closed here. ``attempts`` is the total number of tries (1 + 2
    retries by default).
    """
    if not model_url:
        raise DecisionError("no model server address", retryable=False)

    url = _endpoint(model_url)
    # Every image is scaled up to MIN_SIDE before the request, the way the model
    # was benchmarked; a raw ~100 px tile crop would be out of distribution.
    scaled: list[bytes | str] = [at_least_min_side(img) for img in state_images]
    body = request_body(model, scaled, questions, state)
    max_attempts = max(1, attempts)

    created = http_client_factory is None
    client = httpx.AsyncClient(timeout=timeout_s) if created else http_client_factory()
    started = _now_ms()
    last: DecisionError | None = None
    try:
        for attempt in range(1, max_attempts + 1):
            try:
                result = await _once(client, url, body, api_key, timeout_s)
                result["latency_ms"] = _now_ms() - started
                result["attempts"] = attempt
                return result
            except DecisionError as err:
                last = err
                if attempt < max_attempts and err.retryable:
                    await _backoff(attempt, backoff_base_s)
                    continue
                raise
    finally:
        if created:
            await client.aclose()
    raise last or DecisionError("model api call failed", retryable=False)


async def _backoff(attempt: int, base_s: float) -> None:
    """Jittered exponential backoff: base * 2^(attempt-1) plus a random slice,
    as Captain's ``backoff``. ``base_s == 0`` disables the wait (used in tests)."""
    if base_s <= 0:
        return
    delay = base_s * (2 ** (attempt - 1)) + random.random() * (base_s / 2)
    await asyncio.sleep(delay)


def _now_ms() -> float:
    return time.monotonic() * 1000.0


async def model_reachable(
    model_url: str,
    *,
    timeout_s: float = 2.0,
    http_client_factory: Callable[[], httpx.AsyncClient] | None = None,
) -> bool:
    """Fast liveness pre-check: GET the model base URL and treat any HTTP
    response (even a 404) as reachable, a connection error or timeout as not.

    The caller runs this before a solve so that, when the model host is down, a
    captcha falls back to the human path at once instead of paying the
    per-request solve timeout.
    """
    if not model_url:
        return False
    created = http_client_factory is None
    client = httpx.AsyncClient(timeout=timeout_s) if created else http_client_factory()
    try:
        await client.get(model_url.rstrip("/") + "/", headers={"user-agent": USER_AGENT})
        return True
    except Exception:
        return False
    finally:
        if created:
            await client.aclose()
