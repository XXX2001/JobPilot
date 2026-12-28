"""One request budget per job site, for signed-out page requests.

Search pages and posting pages of a site share it. A request needs a grant
(:func:`reserve`); the answer is reported with :func:`settle`. The budget keeps a wait with a
random spread between two requests, a daily count, and a longer wait after a refusal. Its
state is a row of ``host_budgets``, so it holds across runs and restarts.

The pace exists to stay inside what a site accepts. Nothing here hides a request: when a site
refuses, JobPilot stops asking it and waits.
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import random
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urlsplit

from sqlalchemy import select, update
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.exc import OperationalError

from backend.config import settings
from backend.database import AsyncSessionLocal
from backend.models.job import HostBudget
from backend.utils.time import naive_utc_now

logger = logging.getLogger(__name__)

# A Retry-After longer than this is taken as this.
MAX_RETRY_AFTER_S = 7 * 86400
# Second-level names that are part of a public suffix ("indeed.co.uk").
_SUFFIX_PARTS = frozenset({"co", "com", "org", "net", "gov", "ac", "edu"})
_rng = random.Random()
_locks: dict[str, asyncio.Lock] = {}


def _boot_id() -> str:
    """Names the run of the monotonic clock: this boot on Linux, else this process."""
    try:
        return Path("/proc/sys/kernel/random/boot_id").read_text(encoding="ascii").strip()
    except OSError:
        return "process-" + uuid.uuid4().hex


_BOOT_ID = _boot_id()


class BudgetWait(RuntimeError):
    """The site may not be asked now. ``until`` is the earliest time to try again (naive UTC)."""

    def __init__(self, host: str, until: datetime, reason: str) -> None:
        super().__init__(f"{host}: {reason}")
        self.host, self.until, self.reason = host, until, reason
        # Read when raised, on the budget's own clock.
        self.seconds = max(0.0, (until - _now()).total_seconds())


@dataclass(frozen=True)
class Ticket:
    """A granted request."""

    host: str
    gap: float  # the drawn wait before the next request, in seconds
    kind: str


def _now() -> datetime:
    return naive_utc_now()


def _monotonic() -> float:
    """Seconds on a clock that nobody can set. Where the system has one, the clock that also
    runs while the computer is suspended: a night asleep is time that has passed."""
    boottime = getattr(time, "CLOCK_BOOTTIME", None)
    if boottime is not None:
        try:
            return time.clock_gettime(boottime)
        except OSError:
            pass
    return time.monotonic()


# One company, one budget: these boards answer on a domain per country.
_FAMILIES = ("google", "indeed", "glassdoor", "linkedin")


def site_key(url: str) -> str:
    """The site a URL belongs to: its registrable domain, so that ``www.`` and a country
    subdomain share one budget. The country domains of one job board (``indeed.fr``,
    ``google.co.uk``) are one site. An address without a domain is its own site."""
    host = (urlsplit(url).hostname or "").lower().rstrip(".")
    if not host:
        raise ValueError("The URL names no host")
    try:
        ipaddress.ip_address(host)
        return host
    except ValueError:
        pass
    parts = host.split(".")
    keep = 3 if len(parts) >= 3 and len(parts[-1]) == 2 and parts[-2] in _SUFFIX_PARTS else 2
    if len(parts) >= keep and parts[-keep] in _FAMILIES:
        return parts[-keep] + ".com"
    return ".".join(parts[-keep:])


def _gap_range() -> tuple[float, float]:
    low, high = settings.BOARD_GAP_SECONDS
    return float(low), float(high)


def retry_after_seconds(headers, now: datetime | None = None) -> float | None:
    """The ``Retry-After`` of an answer in seconds (a number or an HTTP date), else None."""
    value = ""
    try:
        for name, text in dict(headers or {}).items():
            if str(name).lower() == "retry-after":
                value = str(text).strip()
    except (TypeError, ValueError):
        return None
    if not value:
        return None
    try:
        seconds = float(value)
    except ValueError:
        try:
            when = parsedate_to_datetime(value)
        except (TypeError, ValueError):
            return None
        if when.tzinfo is not None:
            when = when.astimezone(timezone.utc).replace(tzinfo=None)
        seconds = (when - (now or _now())).total_seconds()
    if seconds != seconds or seconds < 0:  # not a number, or a date in the past
        return 0.0
    return min(seconds, MAX_RETRY_AFTER_S)


def _repair_clock(row: HostBudget, now: datetime) -> bool:
    """A stored time further ahead than any wait this module sets means that the clock was
    set back. Start again from now, so that the site is neither asked early nor left alone
    for ever. Returns True when the row was changed."""
    high = timedelta(seconds=_gap_range()[1])
    slack = timedelta(seconds=60)
    changed = False
    if row.last_request_at is not None and row.last_request_at > now + slack:
        row.last_request_at, row.next_allowed_at, changed = now, now + high, True
    if row.next_allowed_at is not None and row.next_allowed_at > now + high + slack:
        row.next_allowed_at, changed = now + high, True
    block = timedelta(seconds=row.block_seconds)
    if row.blocked_until is not None and row.blocked_until > now + block + slack:
        row.blocked_until, changed = now + block, True
    if row.day is not None and row.day > now.date():
        row.day, changed = now.date(), True  # keep the count: these requests were made
    return changed


def _refusal(row: HostBudget, now: datetime) -> BudgetWait | None:
    """Why ``row`` allows no request at ``now``, or None."""
    if row.blocked_until is not None and row.blocked_until > now:
        return BudgetWait(row.host, row.blocked_until, f"refused ({row.last_note or 'refusal'})")
    if row.next_allowed_at is not None and row.next_allowed_at > now:
        return BudgetWait(row.host, row.next_allowed_at, "the wait between two requests")
    if row.boot_id == _BOOT_ID and row.mono_at is not None:
        # The wall clock says "now" before the time has passed: it was moved forward.
        left = (row.mono_wait or 0.0) - (_monotonic() - row.mono_at)
        if left > 0:
            reason = "the wait between two requests"
            if row.blocked_until is not None:  # the last answer was a refusal
                reason = f"refused ({row.last_note or 'refusal'})"
            return BudgetWait(row.host, now + timedelta(seconds=left), reason)
    if row.day == now.date() and row.day_count >= settings.BOARD_DAILY_REQUESTS:
        tomorrow = datetime.combine(now.date() + timedelta(days=1), datetime.min.time())
        return BudgetWait(row.host, tomorrow, "the daily number of requests is reached")
    return None


async def _load(db, host: str, *, create: bool) -> HostBudget | None:
    """The site's row with clock repairs stored. The session holds no open change after."""
    if create:
        await db.execute(insert(HostBudget).values(host=host).on_conflict_do_nothing())
    row = (await db.execute(select(HostBudget).where(HostBudget.host == host))).scalar()
    if row is not None and _repair_clock(row, _now()):
        row.revision += 1
    await db.commit()
    return row


async def waits(url_or_host: str) -> BudgetWait | None:
    """Why the site of ``url_or_host`` allows no request now, or None. Grants nothing."""
    host = site_key(url_or_host) if "://" in url_or_host else url_or_host
    async with AsyncSessionLocal() as db:
        try:
            row = await _load(db, host, create=False)
        except OperationalError:
            await db.rollback()
            return BudgetWait(host, _now(), "the budget is in use")
        return None if row is None else _refusal(row, _now())


async def reserve(url: str, kind: str = "search") -> Ticket:
    """Grant one request to the site of ``url`` or raise :class:`BudgetWait`.

    The grant is written before the request leaves, with the next allowed time, so a second
    caller, another run or a restart finds it. ``kind`` is ``search`` or ``enrich``.
    """
    host = site_key(url)
    async with _locks.setdefault(host, asyncio.Lock()), AsyncSessionLocal() as db:
        try:
            row = await _load(db, host, create=True)
            assert row is not None
            now = _now()
            refusal = _refusal(row, now)
            if refusal is not None:
                raise refusal
            low, high = _gap_range()
            gap = _rng.uniform(low, high)
            same_day = row.day == now.date()
            # Only the writer that read this revision gets the request.
            granted = await db.execute(
                update(HostBudget)
                .where(HostBudget.host == host, HostBudget.revision == row.revision)
                .values(
                    revision=row.revision + 1,
                    last_request_at=now,
                    next_allowed_at=now + timedelta(seconds=gap),
                    day=now.date(),
                    day_count=(row.day_count if same_day else 0) + 1,
                    day_enriched=(row.day_enriched if same_day else 0)
                    + (1 if kind == "enrich" else 0),
                    last_kind=kind,
                    boot_id=_BOOT_ID,
                    mono_at=_monotonic(),
                    mono_wait=gap,
                )
                .execution_options(synchronize_session=False)
            )
            if getattr(granted, "rowcount", 0) != 1:
                await db.rollback()
                raise BudgetWait(host, now + timedelta(seconds=low), "another request was first")
            await db.commit()
        except OperationalError as exc:  # another writer holds the database
            await db.rollback()
            raise BudgetWait(
                host, _now() + timedelta(seconds=_gap_range()[0]), "the budget is in use"
            ) from exc
        return Ticket(host, gap, kind)


async def settle(
    ticket: Ticket,
    *,
    refused: bool,
    retry_after: float | None = None,
    note: str = "",
    answered: bool = True,
) -> datetime | None:
    """Record the answer to a granted request. Returns the time until which a refusing site
    is left alone, else None.

    The wait before the next request counts from the answer, not from the request. After a
    refusal the site is left alone for ``Retry-After``; without one, and at each further
    refusal in a row, for the back-off, doubled each time. Only an accepted answer to the
    same kind of request ends the doubling: a search page that is accepted does not forgive
    a refused posting page, and a request without an answer (``answered=False``) forgives
    nothing.
    """
    async with _locks.setdefault(ticket.host, asyncio.Lock()), AsyncSessionLocal() as db:
        row = await _load(db, ticket.host, create=True)
        assert row is not None
        now = _now()
        row.revision += 1
        row.boot_id, row.mono_at, row.mono_wait = _BOOT_ID, _monotonic(), ticket.gap
        row.last_note = note[:200] or None
        row.next_allowed_at = max(row.next_allowed_at or now, now + timedelta(seconds=ticket.gap))
        until = None
        if refused:
            repeats = row.block_count
            # Never shorter than a minute or than the gap, whatever the setting says.
            base = max(float(settings.BOARD_BACKOFF_SECONDS), _gap_range()[1], 60.0)
            ceiling = max(float(settings.BOARD_BACKOFF_MAX_SECONDS), base)
            if retry_after is not None and repeats == 0:
                wait = max(retry_after, _gap_range()[1])
            else:
                doubled = base * 2 ** min(repeats - (retry_after is not None), 20)
                wait = max(retry_after or 0.0, min(doubled, ceiling))
            until = now + timedelta(seconds=wait)
            row.blocked_until, row.block_seconds = until, int(wait) + 1
            row.block_count, row.block_kind = repeats + 1, ticket.kind
            row.mono_wait = max(wait, ticket.gap)  # the refusal also holds on the other clock
            logger.warning(
                "%s refused a request (%s): no request before %s UTC",
                ticket.host,
                note or "refusal",
                until.strftime("%Y-%m-%d %H:%M"),
            )
        elif answered:
            row.blocked_until = None
            if row.block_kind in (None, ticket.kind):
                row.block_count, row.block_seconds, row.block_kind = 0, 0, None
        await db.commit()
        return until


async def charge(ticket: Ticket, final_url: str) -> None:
    """A granted request was redirected to another site: that site was asked too, so its
    wait starts now. Nothing is checked, because the request has already been made."""
    try:
        host = site_key(final_url)
    except ValueError:
        return
    if host == ticket.host:
        return
    async with _locks.setdefault(host, asyncio.Lock()), AsyncSessionLocal() as db:
        row = await _load(db, host, create=True)
        assert row is not None
        now = _now()
        same_day = row.day == now.date()
        row.revision += 1
        row.last_request_at = now
        row.next_allowed_at = max(row.next_allowed_at or now, now + timedelta(seconds=ticket.gap))
        row.day, row.day_count = now.date(), (row.day_count if same_day else 0) + 1
        if not same_day:
            row.day_enriched = 0
        if not (row.boot_id == _BOOT_ID and row.mono_at is not None
                and (row.mono_wait or 0.0) - (_monotonic() - row.mono_at) > ticket.gap):
            row.boot_id, row.mono_at, row.mono_wait = _BOOT_ID, _monotonic(), ticket.gap
        await db.commit()


async def enriched_today() -> int:
    """Posting pages read today, over all sites."""
    async with AsyncSessionLocal() as db:
        rows = (
            (
                await db.execute(
                    select(HostBudget.day_enriched).where(HostBudget.day == _now().date())
                )
            )
            .scalars()
            .all()
        )
    return sum(rows)


async def snapshot() -> list[HostBudget]:
    """Every site's budget row, for status texts."""
    async with AsyncSessionLocal() as db:
        return list((await db.execute(select(HostBudget).order_by(HostBudget.host))).scalars())


__all__ = [
    "BudgetWait",
    "Ticket",
    "charge",
    "enriched_today",
    "reserve",
    "retry_after_seconds",
    "settle",
    "site_key",
    "snapshot",
    "waits",
]
