"""Copies new Gmail messages into the database."""

from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime

import httpx
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.ws import manager
from backend.api.ws_models import GmailMessageReceived, GmailSyncStatus
from backend.config import settings
from backend.database import AsyncSessionLocal
from backend.gmail.auth import GmailTokenManager
from backend.gmail.classifier_heuristics import about_an_application, classify
from backend.gmail.client import GmailRestClient
from backend.gmail.credentials import load_credential
from backend.models.gmail import GmailMessage
from backend.monitor.notify import notify_text
from backend.utils.time import naive_utc_now

logger = logging.getLogger(__name__)

# The whole alert: it names no sender and no subject, whichever source saw the mail.
ALERT_TEXT = "An employer answered. Open your mail."
_RETRY_DELAYS_S = (1.0, 4.0)
_DOWNLOADS = 10
_LEFT_OUT = {"SENT", "DRAFT", "SPAM", "TRASH"}
# The poll and the "sync now" button may ask for one account at the same time.
_account_locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)


class _Header(BaseModel):
    name: str = ""
    value: str = ""


class _Headers(BaseModel):
    headers: list[_Header] = []


class _Mail(BaseModel):
    """A message as Gmail describes it: headers and preview line, never the body."""

    id: str
    thread_id: str = Field(default="", alias="threadId")
    labels: list[str] = Field(default=[], alias="labelIds")
    snippet: str | None = None
    payload: _Headers = _Headers()
    internal_date: object = Field(default=None, alias="internalDate")  # ms since 1970, as text

    def header(self, name: str) -> str | None:
        found = (h.value for h in self.payload.headers if h.name.lower() == name)
        return next(found, None)

    @property
    def arrived(self) -> datetime | None:
        """When Gmail received it: the sender does not write this one."""
        if not isinstance(self.internal_date, str):
            return None
        try:
            return datetime(1970, 1, 1) + timedelta(milliseconds=int(self.internal_date))
        except (ValueError, OverflowError):
            return None

    @property
    def dated(self) -> datetime:
        try:
            date = parsedate_to_datetime(self.header("date") or "")
            return date.astimezone(UTC).replace(tzinfo=None) if date.tzinfo else date
        except (ValueError, OverflowError):  # the sender can write anything
            return self.arrived or naive_utc_now()

    @property
    def from_employers(self) -> bool:
        """Not the owner's own mail, and in no category but the personal one."""
        return not any(
            label in _LEFT_OUT
            or (label.startswith("CATEGORY_") and label != "CATEGORY_PERSONAL")
            for label in self.labels
        )


async def store_mail(db: AsyncSession, **values: object) -> GmailMessage | None:
    """Add one mail; None when it was stored before. The caller commits."""
    row = insert(GmailMessage).values(**values, classified_by="heuristic")
    row = row.on_conflict_do_nothing(index_elements=["gmail_message_id"]).returning(GmailMessage)
    return await db.scalar(row)


async def sync_account(tokens: GmailTokenManager, email: str) -> int:
    """Copy the new mail of one account. Returns how many messages are new."""
    async with _account_locks[email]:
        return await _sync(tokens, email)


async def _sync(tokens: GmailTokenManager, email: str) -> int:
    async with AsyncSessionLocal() as db:
        account = await load_credential(db, email)
    if account is None or not account.enabled:
        return 0
    async with GmailRestClient(await tokens.access_token(email)) as client:
        ids, cursor = await _new_ids(client, account.history_id)
        ids = await _not_stored(ids)
        slots = asyncio.Semaphore(_DOWNLOADS)
        answers = await asyncio.gather(
            *(_download(client, slots, mail_id) for mail_id in ids), return_exceptions=True
        )
    # The first sync, and mail from long before the last one, are no news.
    news_since = (
        account.last_synced_at - timedelta(hours=1)
        if account.history_id and account.last_synced_at
        else datetime.max
    )
    inserted, alerted = 0, False
    for mail in answers:
        if not isinstance(mail, _Mail) or not mail.from_employers:
            continue
        row = await _store(email, mail)
        if row is None:
            continue
        inserted += 1
        # After the commit, before a later message or broadcast can fail.
        if not alerted and (mail.arrived or datetime.min) >= news_since and await _rings(row):
            alerted = True
            await _alert()
        await manager.broadcast(
            GmailMessageReceived(
                gmail_message_id=row.gmail_message_id,
                from_address=row.from_address,
                subject=row.subject,
                category=row.category,
                category_confidence=row.category_confidence,
            )
        )
    if any(isinstance(answer, BaseException) for answer in answers):
        cursor = account.history_id  # the next sync asks for the same mail again
    else:
        await _move_cursor(email, cursor)
    await manager.broadcast(
        GmailSyncStatus(messages_synced=inserted, progress=1.0, last_history_id=cursor)
    )
    return inserted


async def _new_ids(client: GmailRestClient, start: str | None) -> tuple[list[str], str]:
    """The mail since the cursor *start*, and the new cursor. Without a cursor, or with one
    that Gmail has forgotten (404), the last weeks of mail."""
    if start is not None:
        try:
            return await _since(client, start)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code != 404:
                raise
            logger.info("Gmail history cursor expired; backfilling from a fresh profile")
    cursor = str((await client.get_profile())["historyId"])
    query = f"newer_than:{settings.GMAIL_BACKFILL_DAYS}d category:primary"
    ids: list[str] = []
    token: str | None = None
    while True:
        page = await client.messages_list(q=query, page_token=token)
        ids += [message["id"] for message in page.get("messages", [])]
        token = page.get("nextPageToken")
        if not token:
            return ids, cursor


async def _since(client: GmailRestClient, start: str) -> tuple[list[str], str]:
    ids: list[str] = []
    cursor, token = start, None
    while True:
        page = await client.history_list(start, page_token=token)
        for entry in page.get("history", []):
            ids += [added["message"]["id"] for added in entry.get("messagesAdded", [])]
        cursor = str(page.get("historyId", cursor))
        token = page.get("nextPageToken")
        if not token:
            return ids, cursor


async def _not_stored(ids: Iterable[str]) -> list[str]:
    """Without the messages that an earlier, partly failed sync stored."""
    ids = list(dict.fromkeys(ids))
    known: set[str] = set()
    async with AsyncSessionLocal() as db:
        for start in range(0, len(ids), 500):
            some = GmailMessage.gmail_message_id.in_(ids[start : start + 500])
            known.update(await db.scalars(select(GmailMessage.gmail_message_id).where(some)))
    return [mail_id for mail_id in ids if mail_id not in known]


async def _download(
    client: GmailRestClient, slots: asyncio.Semaphore, mail_id: str
) -> _Mail | None:
    """One message, or None when Gmail will never serve it.

    Rate limits, server errors and lost connections are tried again, then raised, so that the
    cursor stays. So are 401 and 403: they concern the account, not this message.
    """
    async with slots:
        for delay in (*_RETRY_DELAYS_S, None):
            try:
                return _Mail.model_validate(await client.messages_get(mail_id))
            except httpx.HTTPStatusError as exc:
                status = exc.response.status_code
                logger.warning("Gmail message %s: HTTP %s", mail_id, status)
                if status in {401, 403} or delay is None:
                    raise
                if status < 500 and status not in {408, 429}:
                    return None
            except httpx.TransportError as exc:
                logger.warning("Gmail message %s: %s", mail_id, type(exc).__name__)
                if delay is None:
                    raise
            await asyncio.sleep(delay)
    return None


async def _store(account_email: str, mail: _Mail) -> GmailMessage | None:
    sender, subject = mail.header("from") or "", mail.header("subject")
    category, confidence, vendor = classify(sender, subject, mail.snippet)
    address = sender.partition("<")[2].partition(">")[0] or sender
    async with AsyncSessionLocal() as db:
        row = await store_mail(
            db,
            gmail_message_id=mail.id,
            gmail_thread_id=mail.thread_id or mail.id,
            account_email=account_email,
            from_address=sender,
            from_domain=address.rpartition("@")[2].strip().lower(),
            to_address=mail.header("to"),
            subject=subject,
            snippet=mail.snippet,
            received_at=mail.dated,
            category=category,
            category_confidence=confidence,
            ats_vendor=vendor,
        )
        await db.commit()
    return row


async def _rings(row: GmailMessage) -> bool:
    """An invitation or an offer, when this mail or an earlier one of its thread is about an
    application."""
    if row.category not in {"interview_invite", "offer"}:
        return False
    texts = select(GmailMessage.from_address, GmailMessage.subject, GmailMessage.snippet)
    async with AsyncSessionLocal() as db:
        thread = await db.execute(texts.where(GmailMessage.gmail_thread_id == row.gmail_thread_id))
    return any(about_an_application(*mail) for mail in thread)


async def _alert() -> None:
    try:
        await notify_text("JobPilot", ALERT_TEXT)
    except Exception as exc:  # noqa: BLE001 - a lost alert must not stop the sync
        logger.warning("Gmail alert failed: %s", type(exc).__name__)  # the text may be private


async def _move_cursor(email: str, cursor: str) -> None:
    async with AsyncSessionLocal() as db:
        account = await load_credential(db, email)
        if account is not None:
            account.history_id = cursor
            account.last_synced_at = naive_utc_now()
            await db.commit()
