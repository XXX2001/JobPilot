"""Read the mail list of the signed-in JobPilot Chrome, without opening a mail.

A tab of its own shows a Gmail search. Only the rows of the list are read: sender, subject,
preview line, time and whether the mail is unread. The tab is never clicked and nothing is
typed in it, so no mail is opened, marked, moved or sent. Every row goes through the
caller's ``keep`` at once; what it does not keep leaves this module nowhere.

The list is read by the element names of Gmail's own page (``_READ``). They were written
from knowledge of that page and never checked against the live site: when they are absent,
the read ends with NotReadable and keeps nothing.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable, Collection
from contextlib import suppress
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, Generic, TypeVar
from urllib.parse import quote_plus, unquote_plus, urlsplit

from playwright.async_api import BrowserContext, Page
from playwright.async_api import Error as PlaywrightError

from backend.applier.harness.mailbox import (
    SignInNeeded,
    _address,
    _find_account,
    _gmail_url,
    _SignedOut,
    google_session,
    keep_on_gmail,
)
from backend.browser.chrome import new_tab
from backend.utils.time import naive_utc_now

MAX_PAGES = 3  # pages of the search that one read may load
LIST_WAIT_S = 30.0  # for Gmail to draw the list
READ_TIMEOUT_S = 150.0  # one read as a whole
_POLL_S = 0.5
# Sent mail, drafts and chats are the owner's own words: the search leaves them out.
_QUERY = "after:{day} -in:sent -in:draft -in:chats"
_HEX_ID = re.compile(r"[0-9a-f]{8,32}")
_ADDRESS = re.compile(r"[^\s<>()\"',;]+@[\w.-]+\w")
# Gmail began in 2004; a message number holds its time in milliseconds above 20 bits
# (assumed from Gmail's numbers, not documented by Google).
_FIRST_MAIL = datetime(2004, 1, 1)

# Reads only: attributes and text of the list that is on the screen.
_READ = """() => {
  const main = document.querySelector('div[role="main"]');
  if (!main) return null;
  const text = node => (node ? node.textContent || '' : '');
  return {
    title: document.title,
    empty: !!main.querySelector('td.TC'),
    rows: [...main.querySelectorAll('tr.zA')].map(row => {
      const ids = row.querySelector('[data-legacy-thread-id]');
      const id = name => (ids ? ids.getAttribute(name) || '' : '');
      return {
        thread: id('data-legacy-thread-id'),
        message: id('data-legacy-last-non-draft-message-id')
          || id('data-legacy-last-message-id') || id('data-legacy-thread-id'),
        senders: [...row.querySelectorAll('span[email]')].map(sender => ({
          address: sender.getAttribute('email') || '',
          name: sender.getAttribute('name') || text(sender),
        })),
        subject: row.querySelector('.bog') ? text(row.querySelector('.bog')) : null,
        snippet: text(row.querySelector('.y2')),
        unread: row.classList.contains('zE'),
      };
    }),
  };
}"""


class NotReadable(RuntimeError):
    """The mailbox did not show what was expected. The text is a short code, never mail."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class Row:
    """One line of the mail list: the newest mail of a conversation."""

    message_id: str
    thread_id: str
    sender_name: str
    sender_address: str
    subject: str
    snippet: str
    received: datetime  # naive UTC, from the message number
    unread: bool


T = TypeVar("T")


@dataclass
class ListRead(Generic[T]):
    kept: list[T]
    rows: int = 0  # rows that were read, kept or not
    pages: int = 0
    complete: bool = True  # False when older mail of the search was left unread
    mailbox: str = ""  # the address that Gmail names as the mailbox; empty when it names none
    # Whether that is the applicant's address; None when one of the two is not known.
    same_mailbox: bool | None = None


def _clean(text: Any, limit: int) -> str:
    return re.sub(r"\s+", " ", text if isinstance(text, str) else "").strip()[:limit]


def _id(value: Any) -> str:
    value = value.strip().lower() if isinstance(value, str) else ""
    return value if _HEX_ID.fullmatch(value) else ""


def _received(message_id: str, now: datetime) -> datetime | None:
    try:
        at = datetime(1970, 1, 1) + timedelta(milliseconds=int(message_id, 16) >> 20)
    except (ValueError, OverflowError):
        return None
    return at if _FIRST_MAIL <= at <= now + timedelta(days=1) else None


def parse_rows(found: Any, owners: Collection[str], now: datetime) -> list[Row]:
    """The rows that hold everything a row must hold. *owners*: the owner's own addresses."""
    rows: list[Row] = []
    for item in found if isinstance(found, list) else []:
        if not isinstance(item, dict) or not isinstance(item.get("subject"), str):
            continue
        thread, message = _id(item.get("thread")), _id(item.get("message"))
        received = _received(message, now) if thread and message else None
        if received is None:
            continue
        senders = [
            (_clean(sender.get("name"), 200), sender["address"].strip())
            for sender in item.get("senders") or []
            if isinstance(sender, dict)
            and isinstance(sender.get("address"), str)
            and _ADDRESS.fullmatch(sender["address"].strip())
        ]
        if not senders or _address(senders[-1][1]) in owners:
            # Nobody wrote, or the newest mail is the owner's own: the preview line would
            # be their words, not an employer's.
            continue
        name, address = senders[-1]
        rows.append(
            Row(
                message_id=message,
                thread_id=thread,
                sender_name=name,
                sender_address=address.casefold(),
                subject=_clean(item["subject"], 500),
                snippet=_clean(item.get("snippet"), 500).lstrip("-–— \u00a0"),
                received=received,
                unread=item.get("unread") is True,
            )
        )
    return rows


def search_url(account: int, since: date, page: int = 1) -> str:
    query = quote_plus(_QUERY.format(day=since.strftime("%Y/%m/%d")))
    return f"https://mail.google.com/mail/u/{account}/#search/{query}" + (
        f"/p{page}" if page > 1 else ""
    )


async def _show(page: Page, url: str, signed_out: asyncio.Event, *, reload: bool) -> None:
    for last in (False, True):
        try:
            await page.goto(url, wait_until="domcontentloaded")
            if reload:  # Only the part after "#" changed: Gmail is asked for the page again.
                await page.reload(wait_until="domcontentloaded")
            break
        except PlaywrightError:
            if signed_out.is_set():
                raise NotReadable("signed_out") from None
            if last:
                raise NotReadable("no_answer") from None
            # Chrome's error page of an earlier look can arrive now and stop this one: once more.
            await asyncio.sleep(_POLL_S)
    if signed_out.is_set():
        raise NotReadable("signed_out")
    if not _gmail_url(page.url):
        raise NotReadable("other_page")


async def _list(page: Page, signed_out: asyncio.Event) -> dict:
    """What the list shows, once Gmail has drawn it: rows, or its own "nothing found"."""
    loop = asyncio.get_running_loop()
    end = loop.time() + LIST_WAIT_S
    while True:
        if signed_out.is_set():
            raise NotReadable("signed_out")
        if not _gmail_url(page.url):
            raise NotReadable("other_page")
        try:
            found = await page.evaluate(_READ)
        except PlaywrightError:
            found = None  # The page is still loading, or it moved.
        if isinstance(found, dict) and (found.get("rows") or found.get("empty") is True):
            return found
        if loop.time() >= end:
            raise NotReadable("no_list")
        await asyncio.sleep(_POLL_S)


async def read_list(
    context: BrowserContext,
    *,
    email: str,
    since: date,
    keep: Callable[[Row], T | None],
    fresh_after: datetime | None = None,
) -> ListRead[T]:
    """Read the search "mail since *since*" in one owned tab, and close that tab.

    *keep* sees each row once and returns what the caller wants of it, or None. Later pages
    are loaded only while a page ends with mail newer than *fresh_after* (naive UTC; None
    reads up to MAX_PAGES).

    The mailbox of *email* is read when this Chrome is signed in to it. Otherwise the first
    mailbox is read, because the owner may have signed in with another address than the
    one on the applications: the result says so (``same_mailbox``), and neither address
    is logged. NotReadable when Gmail is signed out or does not show the list as expected.
    """
    applicant = _address(email) if "@" in email else ""
    # Without a session Gmail answers with a password box of Chrome, which blocks the tab.
    if not await google_session(context):
        raise NotReadable("signed_out")
    page: Page | None = None
    page_task: asyncio.Task[Page] | None = None
    signed_out = asyncio.Event()
    result: ListRead[T] = ListRead(kept=[])
    try:
        async with asyncio.timeout(READ_TIMEOUT_S):
            # As in the verification reader: the page is closed also when this is cancelled.
            page_task = asyncio.create_task(new_tab(context))
            owned: Page = await asyncio.shield(page_task)
            page = owned
            await keep_on_gmail(context, owned, signed_out)
            account = None
            if applicant:
                try:
                    account = await _find_account(owned, email, signed_out)
                except SignInNeeded:
                    account = None  # Signed in, with other addresses only.
                signed_out.clear()
            account = account or 0
            for number in range(1, MAX_PAGES + 1):
                url = search_url(account, since, number)
                await _show(owned, url, signed_out, reload=number > 1)
                found = await _list(owned, signed_out)
                shown = unquote_plus(urlsplit(owned.url).fragment)
                if shown != unquote_plus(urlsplit(url).fragment):
                    if number == 1:
                        raise NotReadable("other_list")  # Not the search that was asked for.
                    result.complete = False
                    break
                shown_address = _ADDRESS.search(str(found.get("title", "")))
                if number == 1 and shown_address:
                    result.mailbox = shown_address[0]
                    if applicant:
                        result.same_mailbox = _address(shown_address[0]) == applicant
                owners = {applicant, _address(result.mailbox) if result.mailbox else ""} - {""}
                now = naive_utc_now()
                rows = parse_rows(found.get("rows"), owners, now)
                if found.get("rows") and not rows:
                    raise NotReadable("no_list")  # Rows, but none in the known structure.
                result.pages = number
                result.rows += len(rows)
                result.kept.extend(item for item in map(keep, rows) if item is not None)
                oldest = min((row.received for row in rows), default=None)
                if oldest is None or (fresh_after is not None and oldest <= fresh_after):
                    break
                if number == MAX_PAGES:
                    result.complete = False
    except _SignedOut:
        raise NotReadable("signed_out") from None
    except (TimeoutError, PlaywrightError):
        raise NotReadable("no_answer") from None
    finally:
        if page is None and page_task is not None:
            with suppress(PlaywrightError, asyncio.CancelledError):
                page = await asyncio.shield(page_task)
        if page is not None:
            with suppress(PlaywrightError):
                await page.close()
    return result
