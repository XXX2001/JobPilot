"""Source contract: every adapter is one deterministic ``poll()`` — no LLM, no browser."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Annotated, Any, Literal, cast

import httpx
from pydantic import BaseModel, BeforeValidator, ConfigDict, model_validator

from backend.models.schemas import RawJob
from backend.scraping import budget
from backend.scraping.blocks import REFUSED_STATUS
from backend.scraping.json_utils import ITEM_ERRORS, parse_posted_date, skip_item
from backend.security.sanitizer import sanitize_for_prompt, sanitize_url

# "waits": nothing was sent, because the host is left alone until a given time.
ErrorKind = Literal["blocked", "auth", "transient", "waits"]


@dataclass
class PollResult:
    jobs: list[RawJob] = field(default_factory=list[RawJob])
    not_modified: bool = False
    etag: str | None = None
    truncated: bool = False  # result hit the source's page/limit cap


class SourceError(Exception):
    """A poll failed. ``kind`` tells the poller how to back off, ``until`` how long the host is
    left alone."""

    def __init__(self, kind: ErrorKind, detail: str, until: datetime | None = None) -> None:
        super().__init__(f"{kind}: {detail}")
        self.kind = kind
        self.detail = detail
        self.until = until


Config = Mapping[str, Any]  # JobSource.config: {"adapter": ..., and what that adapter needs}
#                  client             cfg     etag        last_scraped_at
PollFn = Callable[[httpx.AsyncClient, Config, str | None, datetime | None], Awaitable[PollResult]]


async def send_logged_out(
    client: httpx.AsyncClient, method: str, url: str, *, page: bool = False,
    ticket: budget.Ticket | None = None,
    **parts: Any,  # noqa: ANN401 - httpx's own
) -> httpx.Response:
    """Send one request with no cookie and no credentials, whatever the client holds, when the
    turn of its host comes.

    Every adapter goes through here (spec D7: logged out always). Redirects are
    not followed: httpx would add the cookie jar back on the next hop. All boards of one
    application system share its host: their requests go one after the other, a few seconds
    apart, and a refusal stops them all for as long as the host asks (``Retry-After``). Unless a
    ``page`` is asked for, a page with status 200 is a refusal too: a check in place of the data.
    ``ticket``: the turn that the caller took already.
    """
    ticket = ticket or await _turn(url)
    request = client.build_request(method, url, **parts)
    request.headers.pop("cookie", None)  # the shared client's cookie jar
    request.headers.pop("authorization", None)  # a default header on the client
    try:
        response = await client.send(request, auth=None, follow_redirects=False)
    except httpx.HTTPError as exc:
        await budget.settle(ticket, refused=False, note="no answer", answered=False)
        raise SourceError("transient", f"{type(exc).__name__}: {exc}") from exc
    status, kind = response.status_code, response.headers.get("content-type", "").lower()
    check = not page and status < 300 and "text/html" in kind
    note = f"HTML where JSON/XML expected (HTTP {status})" if check else f"HTTP {status}"
    # 401 is about the key of one source, not about the host.
    refused = check or (status in REFUSED_STATUS and status != 401)
    until = await budget.settle(
        ticket, refused=refused, note=note,
        retry_after=budget.retry_after_seconds(response.headers) if refused else None)
    if refused:
        raise SourceError("blocked", note, until)
    return response


async def _turn(url: str) -> budget.Ticket:
    """Wait for the turn of this request. Raises while the host is left alone."""
    while True:
        try:
            return await budget.reserve(url, public=True)
        except budget.BudgetWait as wait:
            if wait.kind in ("refused", "daily"):
                raise SourceError("waits", str(wait), wait.until) from wait
            await asyncio.sleep(max(wait.seconds, 0.05))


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
Posted = Annotated[datetime | None, BeforeValidator(parse_posted_date)]
EpochMs = Annotated[datetime | None, BeforeValidator(from_epoch_ms)]


class Item(BaseModel):
    """A part of a source's answer. A field that is null counts as one that is not there."""

    model_config = ConfigDict(str_strip_whitespace=True, frozen=True)

    @model_validator(mode="before")
    @classmethod
    def _null_is_absent(cls, data: object) -> object:
        if not isinstance(data, dict):
            return data
        fields = cast(dict[str, object], data)
        return {key: value for key, value in fields.items() if value is not None}


def description(text: str) -> str:
    return sanitize_for_prompt(text, 20000, "description")  # the limit of RawJob


def read_jobs(adapter: str, items: Iterable[Any], read: Callable[[Any], RawJob]) -> list[RawJob]:
    """Every item that *read* can turn into a job with a title."""
    jobs: list[RawJob] = []
    for item in items:
        try:
            job = read(item)
        except ITEM_ERRORS as exc:
            skip_item(adapter, exc)
            continue
        if job.external_id and job.title:
            jobs.append(job)
    return jobs


def classify_response(r: httpx.Response) -> None:
    """Raise SourceError unless ``r``, which is no refusal, is a usable answer."""
    status = r.status_code
    if status == 401:
        raise SourceError("auth", "HTTP 401")
    if status >= 400:
        # e.g. 404 for a wrong slug: not a block, the poller just backs off.
        raise SourceError("transient", f"HTTP {status}")
