# pyright: reportPrivateUsage=false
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
from urllib.parse import quote_plus, unquote_plus, urlsplit

from playwright.async_api import BrowserContext, Page
from playwright.async_api import Error as PlaywrightError
from pydantic import BaseModel

from backend.applier.harness.mailbox import (
    SignInNeeded,
    _address,
    _find_account,
    _gmail_url,
    _SignedOut,
    google_session,
    keep_on_gmail,
)
from backend.browser.quiet import own_tab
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

    def __init__(self, reason: str) -> None:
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


@dataclass
class ListRead[T]:
    kept: list[T]
    rows: int = 0  # rows that were read, kept or not
    pages: int = 0
    complete: bool = True  # False when older mail of the search was left unread
    mailbox: str = ""  # the address that Gmail names as the mailbox; empty when it names none
    # Whether that is the applicant's address; None when one of the two is not known.
    same_mailbox: bool | None = None


class _Sender(BaseModel):
    address: str
    name: str


class _Seen(BaseModel):
    """One row as the page shows it. ``subject`` is absent from a row that is no mail."""

    thread: str
    message: str
    senders: list[_Sender]
    subject: str | None
    snippet: str
    unread: bool


class _List(BaseModel):
    title: str
    empty: bool
    rows: list[_Seen]


def _clean(text: str, limit: int) -> str:
    return " ".join(text.split())[:limit]


def _received(message_id: str, now: datetime) -> datetime | None:
    try:
        at = datetime(1970, 1, 1) + timedelta(milliseconds=int(message_id, 16) >> 20)
    except (ValueError, OverflowError):
        return None
    return at if _FIRST_MAIL <= at <= now + timedelta(days=1) else None


def _row(seen: _Seen, owners: Collection[str], now: datetime) -> Row | None:
    """A row that holds everything a mail must hold. *owners*: the owner's own addresses."""
    thread, message = seen.thread.strip().lower(), seen.message.strip().lower()
    senders = [one for one in seen.senders if _ADDRESS.fullmatch(one.address.strip())]
    # When nobody wrote, or the newest mail is the owner's own, the preview line would be
    # their words, not an employer's.
    if (seen.subject is None or not _HEX_ID.fullmatch(thread) or not _HEX_ID.fullmatch(message)
            or not senders or _address(senders[-1].address.strip()) in owners):
        return None
    received = _received(message, now)
    return received and Row(
        message_id=message,
        thread_id=thread,
        sender_name=_clean(senders[-1].name, 200),
        sender_address=senders[-1].address.strip().casefold(),
        subject=_clean(seen.subject, 500),
        snippet=_clean(seen.snippet, 500).lstrip("-–— \u00a0"),
        received=received,
        unread=seen.unread,
    )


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


async def _list(page: Page, signed_out: asyncio.Event) -> _List:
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
        if found is not None:
            shown = _List.model_validate(found)
            if shown.rows or shown.empty:
                return shown
        if loop.time() >= end:
            raise NotReadable("no_list")
        await asyncio.sleep(_POLL_S)


async def _account(page: Page, email: str, signed_out: asyncio.Event) -> int:
    """The number of the applicant's mailbox in this Chrome, else the first one."""
    found = None
    if "@" in email:
        with suppress(SignInNeeded):  # Signed in, with other addresses only.
            found = await _find_account(page, email, signed_out)
        signed_out.clear()
    return found or 0


async def read_list[T](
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
    # Without a session Gmail answers with a password box of Chrome, which blocks the tab.
    if not await google_session(context):
        raise NotReadable("signed_out")
    signed_out = asyncio.Event()
    result: ListRead[T] = ListRead(kept=[])
    try:
        # The tab is closed whatever happens, also when this read is cancelled or runs out
        # of time.
        async with asyncio.timeout(READ_TIMEOUT_S), own_tab(context) as owned:
            await keep_on_gmail(context, owned, signed_out)
            account = await _account(owned, email, signed_out)
            for number in range(1, MAX_PAGES + 1):
                url = search_url(account, since, number)
                await _show(owned, url, signed_out, reload=number > 1)
                found = await _list(owned, signed_out)
                if unquote_plus(urlsplit(owned.url).fragment) != unquote_plus(
                        urlsplit(url).fragment):
                    if number == 1:
                        raise NotReadable("other_list")  # Not the search that was asked for.
                    result.complete = False
                    break
                if not _take(found, email, keep, fresh_after, result):
                    break
            else:
                result.complete = False
    except _SignedOut:
        raise NotReadable("signed_out") from None
    except (TimeoutError, PlaywrightError):
        raise NotReadable("no_answer") from None
    return result


def _take[T](
    found: _List, email: str, keep: Callable[[Row], T | None], fresh_after: datetime | None,
    result: ListRead[T],
) -> bool:
    """Add one page to *result*. Whether an older page can hold mail that is new."""
    applicant = _address(email) if "@" in email else ""
    if not result.pages and (title := _ADDRESS.search(found.title)):
        result.mailbox = title[0]
        result.same_mailbox = _address(title[0]) == applicant if applicant else None
    owners = {applicant, _address(result.mailbox) if result.mailbox else ""} - {""}
    now = naive_utc_now()
    rows = [row for seen in found.rows if (row := _row(seen, owners, now))]
    if found.rows and not rows:
        raise NotReadable("no_list")  # Rows, but none in the known structure.
    result.pages += 1
    result.rows += len(rows)
    result.kept += [kept for row in rows if (kept := keep(row)) is not None]
    return bool(rows) and (
        fresh_after is None or min(row.received for row in rows) > fresh_after)
