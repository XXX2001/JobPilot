"""The phone page: its setting, the link of a waiting tab, the page and its socket.

``/api/handover`` is for the owner's own screens and follows the rules of every other route.
``/handover`` is what the phone opens: see ``backend/api/access.py#PHONE_PATH`` for who may
ask for it. The link's secret part is never in a request line: the page sends it as the
first message of the socket.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import secrets
from datetime import datetime
from pathlib import Path
from typing import Annotated, Literal, cast

from fastapi import APIRouter, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, ConfigDict, StrictBool, StringConstraints

from backend.api.answers import PrivateValidationRoute
from backend.applier import handover
from backend.browser import choices
from backend.config import settings

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/handover",
    tags=["handover"],
    redirect_slashes=False,
    route_class=PrivateValidationRoute,
)
phone = APIRouter(tags=["handover"], redirect_slashes=False)

FRAME_SECONDS = 0.3
FIRST_MESSAGE_S = 10
GONE = 4401  # a wrong link, an old one, one that ended: always this answer
DONE = 4400
MOVED = 4402  # the same link was opened on another page
_PAGE = Path(__file__).with_name("handover_page.html")


class SettingInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    on: StrictBool
    address: Annotated[str, StringConstraints(max_length=300, strip_whitespace=True)] = ""


class SettingOut(BaseModel):
    on: bool
    address: str  # what the owner typed; empty: links work on this computer only
    starts_with: str  # where a link starts now
    alerts: bool  # NTFY_URL is set, so the link is also sent there


class LinkInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: int


class LinkOut(BaseModel):
    url: str
    kind: Literal["captcha", "signin", "press"]
    expires_at: datetime


def _setting() -> SettingOut:
    on, chosen = choices.phone_handover()
    return SettingOut(
        on=on, address=chosen, starts_with=handover.address(), alerts=bool(settings.NTFY_URL)
    )


@router.get("")
async def get_setting() -> SettingOut:
    return _setting()


@router.put("")
async def put_setting(body: SettingInput) -> SettingOut:
    """Switch the phone page on or off and choose where its links start."""
    problem = handover.link_problem(body.address)
    if problem:
        raise HTTPException(422, problem)
    choices.remember_phone_handover(body.on, body.address)
    if not body.on:
        handover.end_all()
    return _setting()


@router.post("/link")
async def link(body: LinkInput) -> LinkOut:
    """The link of the form that waits now. A command, so that it needs the local session."""
    found = handover.of_request(body.request_id)
    if found is None:
        raise HTTPException(404, "This form does not wait for you now")
    return LinkOut(url=found.link, kind=found.kind, expires_at=found.expires_at)  # type: ignore[arg-type]


@phone.get("/handover", include_in_schema=False)
async def page(request: Request) -> HTMLResponse:
    """The same page for everyone: it holds nothing until the socket accepts a link."""
    nonce = secrets.token_urlsafe(16)
    # Older phones do not count a socket as 'self'. The access boundary checked the name.
    host = request.headers.get("host", "")
    sockets = f" ws://{host} wss://{host}" if re.fullmatch(r"[A-Za-z0-9.\-\[\]:]+", host) else ""
    return HTMLResponse(
        _PAGE.read_text(encoding="utf-8").replace("{{nonce}}", nonce),
        headers={
            "Cache-Control": "no-store",
            "Referrer-Policy": "no-referrer",
            "X-Content-Type-Options": "nosniff",
            "X-Frame-Options": "DENY",
            "Content-Security-Policy": (
                f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; "
                f"img-src blob:; connect-src 'self'{sockets}; base-uri 'none'; form-action 'none'; "
                "frame-ancestors 'none'"
            ),
        },
    )


def _asker(socket: WebSocket) -> str:
    """Whose wrong links are counted together: the connection and what a proxy says of it."""
    peer = socket.client.host if socket.client else ""
    return f"{peer} {socket.headers.get('x-forwarded-for', '')}"[:200]


async def _claim(socket: WebSocket) -> handover.Handover | None:
    """The waiting tab that the first message names, when it comes in time and is right."""
    try:
        async with asyncio.timeout(FIRST_MESSAGE_S):
            first = await socket.receive_json()
    except (TimeoutError, ValueError, KeyError):
        return None  # no message in time, or not JSON
    token = cast(dict[str, object], first).get("token") if isinstance(first, dict) else None
    return handover.claim(token, _asker(socket))


async def _pictures(socket: WebSocket, found: handover.Handover, me: object) -> None:
    last, stalled = None, False
    while found.live and found.viewer is me:
        data = await found.frame()
        if data is None:
            if not stalled and found.live:
                await socket.send_json({"t": "stalled"})
            stalled = True
        elif data != last or stalled:
            last, stalled = data, False
            width, height = found.size
            await socket.send_json(
                {"t": "frame", "w": width, "h": height, "seconds": int(found.seconds_left)})
            await socket.send_bytes(data)
        await asyncio.sleep(FRAME_SECONDS)


async def _events(socket: WebSocket, found: handover.Handover, me: object) -> None:
    while True:
        event = await socket.receive_json()
        if found.viewer is not me:
            return
        if event == {"t": "done"}:
            found.finish()
            return
        await found.input(event)


async def _close(socket: WebSocket, code: int) -> None:
    with contextlib.suppress(Exception):
        await socket.close(code)


@phone.websocket("/handover/ws")
async def view(socket: WebSocket) -> None:
    """Show one waiting tab to the page that holds its link, and pass the owner's input on."""
    await socket.accept()
    try:
        found = await _claim(socket)
    except (WebSocketDisconnect, RuntimeError):
        return
    if found is None:
        return await _close(socket, GONE)
    me = found.attach()
    tasks = [asyncio.create_task(_pictures(socket, found, me)),
             asyncio.create_task(_events(socket, found, me))]
    try:
        await socket.send_json(
            {"t": "hello", "kind": found.kind, "seconds": int(found.seconds_left)}
        )
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    except (WebSocketDisconnect, RuntimeError, OSError) as exc:  # the phone is gone
        logger.debug("The phone page left: %s", type(exc).__name__)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        moved = found.live and found.viewer is not me
        if found.viewer is me:
            found.viewer = None
        await _close(socket, DONE if found.done.is_set() else MOVED if moved else GONE)
