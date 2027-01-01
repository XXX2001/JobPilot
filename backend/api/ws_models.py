"""The messages of the WebSocket, in both directions."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, Field


class Status(BaseModel):
    """One line for the status bar."""

    type: Literal["status"] = "status"
    message: str
    progress: float = 0.0


class ApplyReview(BaseModel):
    type: Literal["apply_review"] = "apply_review"
    job_id: int
    filled_fields: dict[str, str]
    screenshot_base64: str | None = None
    # The snapshot an approval must name (POST .../review-decision).
    review_id: str | None = None
    revision: int | None = None
    # Why a new review round was opened (failed correction, page change…).
    note: str | None = None


class LoginRequired(BaseModel):
    type: Literal["login_required"] = "login_required"
    site: str
    browser_window_title: str


class CaptchaDetected(BaseModel):
    """A form met a CAPTCHA or a block page."""

    type: Literal["captcha_detected"] = "captcha_detected"
    site: str
    job_id: int | None = None
    message: str


class CaptchaResolved(BaseModel):
    """The CAPTCHA is solved, or the wait for it ended."""

    type: Literal["captcha_resolved"] = "captcha_resolved"
    job_id: int | None = None


class GmailSyncStatus(BaseModel):
    type: Literal["gmail_sync_status"] = "gmail_sync_status"
    last_history_id: str | None = None
    messages_synced: int = 0
    progress: float = 0.0


class GmailMessageReceived(BaseModel):
    type: Literal["gmail_message_received"] = "gmail_message_received"
    gmail_message_id: str
    from_address: str
    subject: str | None = None
    category: str | None = None
    category_confidence: float | None = None
    linked_application_id: int | None = None
    link_confidence: float | None = None


class NewMatch(BaseModel):
    """A job the monitor just discovered and matched ."""

    type: Literal["new_match"] = "new_match"
    match_id: int
    job_id: int
    title: str
    company: str
    location: str
    score: float
    source: str
    posted_at: datetime | None
    url: str
    provisional: bool = False  # scored on the title alone
    location_unverified: bool = False  # passed a country filter without proof


class Pong(BaseModel):
    """Server reply to a client `ping`."""

    type: Literal["pong"] = "pong"


WSMessage = Annotated[
    Status | ApplyReview | LoginRequired | CaptchaDetected | CaptchaResolved | GmailSyncStatus
    | GmailMessageReceived | NewMatch | Pong,
    Field(discriminator="type"),
]


# ── From the window ──


class Ping(BaseModel):
    type: Literal["ping"] = "ping"


class CancelApply(BaseModel):
    type: Literal["cancel_apply"] = "cancel_apply"
    job_id: int


class LoginDone(BaseModel):
    type: Literal["login_done"] = "login_done"
    site: str


class LoginCancel(BaseModel):
    type: Literal["login_cancel"] = "login_cancel"
    site: str


ClientMessage = Annotated[
    Ping | CancelApply | LoginDone | LoginCancel, Field(discriminator="type")
]
