"""Source contract: every adapter is one deterministic ``poll()`` — no LLM, no browser."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Annotated, Any, Literal

import httpx
from pydantic import BaseModel, BeforeValidator, ConfigDict, model_validator

from backend.models.schemas import RawJob
from backend.scraping.json_utils import _parse_posted_date
from backend.security.sanitizer import sanitize_for_prompt, sanitize_url

logger = logging.getLogger(__name__)

ErrorKind = Literal["blocked", "auth", "transient"]

# What one malformed item can raise while it is turned into a RawJob (pydantic's
# ValidationError is a ValueError). Adapters skip that item, never the whole poll.
ITEM_ERRORS = (AttributeError, TypeError, ValueError, OverflowError)


@dataclass
class PollResult:
    jobs: list[RawJob] = field(default_factory=list)
    not_modified: bool = False
    etag: str | None = None
    truncated: bool = False  # result hit the source's page/limit cap


class SourceError(Exception):
    """A poll failed. ``kind`` tells the poller how to back off."""

    def __init__(self, kind: ErrorKind, detail: str):
        super().__init__(f"{kind}: {detail}")
        self.kind = kind
        self.detail = detail


Config = Mapping[str, Any]  # JobSource.config: {"adapter": ..., and what that adapter needs}
#                  client             cfg     etag        last_scraped_at
PollFn = Callable[[httpx.AsyncClient, Config, str | None, datetime | None], Awaitable[PollResult]]

# Keyed by JobSource.config["adapter"]; each adapter module registers itself.
ADAPTERS: dict[str, PollFn] = {}


async def send_logged_out(
    client: httpx.AsyncClient, method: str, url: str, **kwargs: Any
) -> httpx.Response:
    """Send one request with no cookie and no credentials, whatever the client holds.

    Every adapter goes through here (spec D7: logged out always). Redirects are
    not followed: httpx would add the cookie jar back on the next hop.
    """
    request = client.build_request(method, url, **kwargs)
    request.headers.pop("cookie", None)  # the shared client's cookie jar
    request.headers.pop("authorization", None)  # a default header on the client
    try:
        return await client.send(request, auth=None, follow_redirects=False)
    except httpx.HTTPError as exc:
        raise SourceError("transient", f"{type(exc).__name__}: {exc}") from exc


def from_epoch_ms(ms: object) -> datetime | None:
    """Epoch ms -> naive UTC; integer timedelta keeps the milliseconds exact."""
    if not isinstance(ms, int) or isinstance(ms, bool):
        return None
    try:
        return datetime(1970, 1, 1) + timedelta(milliseconds=ms)
    except OverflowError:  # a timestamp outside years 1..9999
        return None


def _clean(cap: int) -> BeforeValidator:
    return BeforeValidator(
        lambda text: sanitize_for_prompt(text.strip(), cap) if isinstance(text, str) else text
    )


Ident = Annotated[str, BeforeValidator(str)]
Title = Annotated[str, _clean(300)]
Short = Annotated[str, _clean(200)]
Link = Annotated[str, BeforeValidator(lambda url: sanitize_url(str(url)))]
Posted = Annotated[datetime | None, BeforeValidator(_parse_posted_date)]
EpochMs = Annotated[datetime | None, BeforeValidator(from_epoch_ms)]


class Item(BaseModel):
    """A part of a source's answer. A field that is null counts as one that is not there."""

    model_config = ConfigDict(str_strip_whitespace=True, frozen=True)

    @model_validator(mode="before")
    @classmethod
    def _null_is_absent(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        return {key: value for key, value in data.items() if value is not None}


def description(text: str) -> str:
    return sanitize_for_prompt(text, 20000, "description")  # the limit of RawJob


def read_jobs(adapter: str, items: Iterable[Any], read: Callable[[Any], RawJob]) -> list[RawJob]:
    """Every item that *read* can turn into a job with a title."""
    jobs = []
    for item in items:
        try:
            job = read(item)
        except ITEM_ERRORS as exc:
            skip_item(adapter, exc)
            continue
        if job.external_id and job.title:
            jobs.append(job)
    return jobs


def skip_item(adapter: str, exc: Exception) -> None:
    logger.debug("%s: skipping malformed item: %s: %s", adapter, type(exc).__name__, exc)


def classify_response(r: httpx.Response) -> None:
    """Raise SourceError unless ``r`` is a usable JSON/XML answer.

    A challenge page often comes back as 200 text/html, so the content type is
    checked too: nothing from such a page may be parsed as jobs.
    """
    status = r.status_code
    if status == 401:
        raise SourceError("auth", "HTTP 401")
    if status in (403, 429, 999):
        raise SourceError("blocked", f"HTTP {status}")
    if status >= 400:
        # e.g. 404 for a wrong slug: not a block, the poller just backs off.
        raise SourceError("transient", f"HTTP {status}")
    if "text/html" in r.headers.get("content-type", "").lower():
        raise SourceError("blocked", f"HTML where JSON/XML expected (HTTP {status})")
