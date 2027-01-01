# pyright: strict
"""The small decision model: one request with images and named questions, one answer for each.

It speaks the OpenRouter-compatible Decisions API (``POST {address}/api/v1/decisions``).
"""

from __future__ import annotations

import asyncio
import base64
import io
import random
from collections.abc import Callable, Mapping, Sequence
from typing import Literal, NotRequired, TypedDict

import httpx
from PIL import Image
from pydantic import BaseModel, ValidationError

_USER_AGENT = "captain/0.1 (research)"
#: The model was measured on images of this size: a raw tile of 100 px reads worse.
MIN_SIDE = 300


class DecisionError(Exception):
    """*retryable*: the same request may pass a moment later."""

    def __init__(self, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.retryable = retryable


class Question(TypedDict):
    type: Literal["noul", "box"]  # a probability of yes, or the regions of an object
    instructions: str
    criteria: NotRequired[dict[str, str]]


class Box(TypedDict):
    """A region, as shares of the image from its top left corner."""

    top: float
    bottom: float
    left: float
    right: float


class Answer(TypedDict, total=False):
    noul: float
    boxes: list[Box]


class Reply(TypedDict):
    answers: dict[str, Answer]  # without the questions that the model refused


class _Region(BaseModel):
    box: Box


class _Answer(BaseModel, strict=True):
    """One answer as it is sent: a probability, one region, or a list of regions."""

    type: str = ""
    noul: float | None = None
    box: Box | None = None
    boxes: list[_Region] | None = None

    def read(self) -> Answer:
        if self.noul is not None:
            return {"noul": self.noul}
        if self.box is not None:
            return {"boxes": [self.box]}
        if self.boxes is not None:
            return {"boxes": [region.box for region in self.boxes]}
        raise DecisionError("unrecognised answer payload")


class _Payload(BaseModel):
    answers: dict[str, _Answer] = {}


def image_url(image: bytes) -> str:
    """The image as the API takes it, its short side at least ``MIN_SIDE`` px."""
    picture = Image.open(io.BytesIO(image))
    short = min(picture.size)
    if 0 < short < MIN_SIDE:
        scale = MIN_SIDE / short
        size = round(picture.width * scale), round(picture.height * scale)
        picture = picture.resize(size, Image.Resampling.LANCZOS)  # pyright: ignore[reportUnknownMemberType]
    out = io.BytesIO()
    picture.save(out, format="PNG")
    return "data:image/png;base64," + base64.b64encode(out.getvalue()).decode("ascii")


async def _once(
    client: httpx.AsyncClient, url: str, body: dict[str, object], headers: dict[str, str]
) -> Reply:
    try:
        response = await client.post(url, json=body, headers=headers)
    except httpx.HTTPError as exc:
        raise DecisionError(f"model api request failed: {exc!r}", retryable=True) from exc
    if response.is_error:
        raise DecisionError(
            f"model api {response.status_code}: {response.text[:600]}",
            retryable=response.status_code in (408, 429) or response.status_code >= 500)
    try:
        payload = response.json()
    except ValueError as exc:  # An error page with the status 200.
        raise DecisionError("model api returned a non-JSON body", retryable=True) from exc
    try:
        answers = _Payload.model_validate(payload).answers
    except ValidationError as exc:
        raise DecisionError("malformed answer payload") from exc
    return {"answers": {
        name: answer.read() for name, answer in answers.items() if answer.type != "refusal"}}


async def decide(
    model_url: str, model: str, images: Sequence[bytes], questions: Mapping[str, Question], *,
    api_key: str = "", timeout_s: float = 30.0, attempts: int = 3, state: str = "",
    client: Callable[..., httpx.AsyncClient] = httpx.AsyncClient, backoff_s: float = 0.5,
) -> Reply:
    """Ask once, and again after a fault that can pass. Raises DecisionError."""
    if not model_url:
        raise DecisionError("no model server address")
    headers = {"user-agent": _USER_AGENT}
    if api_key:
        headers["authorization"] = "Bearer " + api_key
    parts: list[object] = [
        {"type": "image_url", "image_url": {"url": image_url(image)}} for image in images]
    body: dict[str, object] = {
        "model": model, "questions": questions, "state": [*parts, *([state] if state else [])]}
    url = model_url.rstrip("/") + "/api/v1/decisions"
    async with client(timeout=timeout_s) as http:
        for attempt in range(1, attempts + 1):
            try:
                return await _once(http, url, body, headers)
            except DecisionError as exc:
                if not exc.retryable or attempt == attempts:
                    raise
                await asyncio.sleep(backoff_s * (2 ** (attempt - 1) + random.random() / 2))
    raise DecisionError("the model was not asked")


async def model_reachable(
    model_url: str, *, timeout_s: float = 2.0,
    client: Callable[..., httpx.AsyncClient] = httpx.AsyncClient,
) -> bool:
    """Whether the server answers at all. A server that is off costs no more than this."""
    try:
        async with client(timeout=timeout_s) as http:
            await http.get(model_url.rstrip("/") + "/", headers={"user-agent": _USER_AGENT})
        return True
    except (httpx.HTTPError, httpx.InvalidURL):
        return False
