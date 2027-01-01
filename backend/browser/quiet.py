# pyright: reportUnknownMemberType=false, reportUnknownVariableType=false
# pyright: reportUnknownArgumentType=false
# Playwright returns what Chrome says as a bare dict.
"""Use the JobPilot Chrome for a read of JobPilot's own, without getting in a form's way.

The Chrome belongs to the owner and to the forms. A reader (the mail list, a posting page of
the search plan) is never the reason it starts. It opens one tab of its own, only while no
form is filled or waits for the owner, ends within a moment when a form starts, and closes
its tab whatever happens. The two readers named above go through the helpers of this module.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable, Coroutine
from contextlib import asynccontextmanager, suppress
from datetime import datetime, timedelta
from typing import Any

from fastapi import FastAPI
from playwright.async_api import BrowserContext, Page
from playwright.async_api import Error as PlaywrightError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.browser import chrome

# A form left to the owner keeps the Chrome theirs for this long; the tab can stay open for
# days after it, and a reader's tab opens behind theirs. Shorter than the gap between two forms
# (SAME_HOST_GAP_SECONDS): with 15 minutes no search ran while the forms of a queue stopped for
# the owner one after the other (live 2027-01-01, 24 searches held back for hours).
HANDED_OVER_MINUTES = 3
BUSY_POLL_S = 0.5


def busy(app: FastAPI) -> bool:
    """Whether a form is being filled, waits for its turn or is in the owner's hands now.

    The engine counts a form from its start to its end, the wait for the owner's sign-in,
    CAPTCHA or press included. A phone link is the owner acting in a tab.
    """
    from backend.applier import handover

    engine = getattr(app.state, "apply_engine", None)
    return bool(engine is not None and engine.busy) or handover.any_live()


async def handed_over(db: AsyncSession, now: datetime) -> bool:
    """Whether a form was left to the owner a moment ago: they are likely in that tab."""
    from backend.applier.prepare import WAITING
    from backend.models.assist import PrepareRequest

    since = now - timedelta(minutes=HANDED_OVER_MINUTES)
    return (
        await db.scalar(
            select(PrepareRequest.id)
            .where(PrepareRequest.status.in_(WAITING), PrepareRequest.finished_at >= since)
            .limit(1)
        )
    ) is not None


@asynccontextmanager
async def running_chrome() -> AsyncIterator[BrowserContext | None]:
    """The running JobPilot Chrome, or None. It is never started for a read."""
    endpoint = await asyncio.to_thread(chrome.running_endpoint)
    if endpoint is None:
        yield None
        return
    from playwright.async_api import async_playwright

    async with async_playwright() as playwright:
        try:
            browser = await chrome.attach(playwright, f"http://127.0.0.1:{endpoint['port']}")
        except chrome.AttachBlocked:
            yield None
            return
        yield browser.contexts[0] if browser.contexts else None


@asynccontextmanager
async def own_tab(context: BrowserContext) -> AsyncIterator[Page]:
    """A background tab of JobPilot's own, closed when the block ends.

    Also when the caller is cancelled while the tab opens: the tab that Chrome then still
    opens is waited for and closed. The context is never closed: it is the owner's session.
    """
    opening: asyncio.Task[Page] = asyncio.create_task(chrome.new_tab(context))
    opened: Page | None = None
    try:
        page = await asyncio.shield(opening)
        opened = page
        yield page
    finally:
        if opened is None:
            with suppress(PlaywrightError, asyncio.CancelledError):
                opened = await asyncio.shield(opening)
        if opened is not None:
            with suppress(PlaywrightError):
                await opened.close()


async def guard_documents(
    context: BrowserContext, page: Page, refuse: Callable[[str], bool]
) -> None:
    """Fail every page that this tab asks for and *refuse* names, before the request leaves.

    Playwright routes only see the first request of a redirect chain. Chrome's Fetch
    interception also pauses every redirected document, so a page that the reader must not
    load (a sign-in page, another site) is never asked for: nothing can be typed or clicked
    there. Only the documents of the tab itself are judged; a frame inside it goes on.
    """
    session = await context.new_cdp_session(page)
    frame_tree = await session.send("Page.getFrameTree")
    main_frame_id = str(frame_tree["frameTree"]["frame"]["id"])

    async def judge(event: dict[str, Any]) -> None:
        refused = True  # a document that cannot be judged is not loaded
        with suppress(Exception):
            refused = event.get("frameId") == main_frame_id and refuse(event["request"]["url"])
        if refused:
            method = "Fetch.failRequest"
            params = {"requestId": event["requestId"], "errorReason": "Aborted"}
        else:
            method = "Fetch.continueRequest"
            params = {"requestId": event["requestId"]}
        with suppress(PlaywrightError):
            await session.send(method, params)

    session.on("Fetch.requestPaused", judge)
    await session.send("Fetch.enable", {"patterns": [{"resourceType": "Document"}]})


async def until_stopped[T](
    read: Coroutine[Any, Any, T],
    stop: Callable[[], BaseException | None],
    *,
    poll_s: float = BUSY_POLL_S,
    expected: tuple[type[BaseException], ...] = (),
) -> T:
    """Run a read, and end it when *stop* returns an exception, which is raised.

    *stop* is asked before the read starts and then every *poll_s*. The read is cancelled
    and waited for before this returns, so its tab is closed by then. Nobody waits for
    that: a form that starts goes on at once, with the reader's tab behind its own for at
    most *poll_s* and the time to close it. *expected*: what the read may raise while it
    is being cancelled.
    """
    reason = stop()
    if reason is not None:
        read.close()  # never started: nothing was opened
        raise reason
    task = asyncio.create_task(read)
    try:
        while True:
            done, _ = await asyncio.wait({task}, timeout=poll_s)
            if done:
                return task.result()
            reason = stop()
            if reason is not None:
                raise reason
    finally:
        if not task.done():
            task.cancel()
            with suppress(asyncio.CancelledError, *expected):
                await task


__all__ = [
    "BUSY_POLL_S",
    "HANDED_OVER_MINUTES",
    "busy",
    "guard_documents",
    "handed_over",
    "own_tab",
    "running_chrome",
    "until_stopped",
]
