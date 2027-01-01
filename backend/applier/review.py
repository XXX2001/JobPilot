# pyright: strict
"""One live attempt: the owner's signals and the filled form he is asked about."""

from __future__ import annotations

import asyncio
import base64
import logging
import uuid
from dataclasses import dataclass, field
from typing import TypedDict

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Page

logger = logging.getLogger(__name__)

#: Rounds of correction and new review before an attempt ends without a send.
MAX_REVIEW_ROUNDS = 5
REVIEW_WAIT_S = 1800

type JobKey = tuple[str, int]


class ReviewSnapshot(TypedDict):
    """What the owner sees; an approval must name its ``review_id`` and ``revision``."""

    job_id: int
    review_id: str
    revision: int
    filled_fields: dict[str, str]
    screenshot_b64: str | None


class ReviewTimedOut(RuntimeError):
    """Nobody answered the review. The form stays as it is; nothing fills it again."""


@dataclass
class Attempt:
    """The engine makes one for each running attempt and drops it when the attempt ends."""

    match_id: int = 0
    job_key: JobKey = ("match", 0)
    confirm: asyncio.Event = field(default_factory=asyncio.Event)
    cancel: asyncio.Event = field(default_factory=asyncio.Event)
    review: ReviewSnapshot | None = None
    revision: int = 0
    corrections: dict[str, str] = field(default_factory=dict[str, str])
    reservation: int | None = None

    def record(self, fields: dict[str, str], screenshot: str | None) -> ReviewSnapshot:
        """A new snapshot, which also answers a client that lost its connection."""
        self.revision += 1
        self.review = ReviewSnapshot(
            job_id=self.match_id, review_id=uuid.uuid4().hex, revision=self.revision,
            filled_fields=fields, screenshot_b64=screenshot)
        return self.review

    async def publish(self, page: Page, fields: dict[str, str], note: str) -> None:
        """Show the filled form to the owner. From here on, only a new approval counts."""
        from backend.api.ws import manager
        from backend.api.ws_models import ApplyReview

        self.confirm.clear()
        self.corrections = {}
        try:
            screenshot = base64.b64encode(await page.screenshot(full_page=False)).decode()
        except PlaywrightError:
            screenshot = None
        shown = self.record(fields, screenshot)
        try:
            await manager.broadcast(ApplyReview(
                type="apply_review", job_id=self.match_id, filled_fields=fields,
                screenshot_base64=screenshot, review_id=shown["review_id"],
                revision=shown["revision"], note=note or None))
        except Exception as exc:  # noqa: BLE001 - he can still read it over HTTP
            logger.warning("Could not show a review: %s", type(exc).__name__)

    async def approved(self) -> bool:
        """Wait for the owner: True on approval, False on cancel."""
        waiters = [asyncio.ensure_future(e.wait()) for e in (self.confirm, self.cancel)]
        try:
            done, _ = await asyncio.wait(
                waiters, timeout=REVIEW_WAIT_S, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for waiter in waiters:
                waiter.cancel()
        if not done:
            raise ReviewTimedOut("Confirmation timed out after 30 minutes")
        return not self.cancel.is_set()

    def approve(self, corrections: dict[str, str]) -> None:
        self.corrections, self.review = corrections, None
        self.confirm.set()

    def stop(self) -> None:
        self.corrections, self.review = {}, None
        self.cancel.set()
