"""One request budget per job site, for signed-out page requests.

Search pages and posting pages of a site share it. A request needs a grant
(:func:`reserve`); the answer is reported with :func:`settle`. The budget keeps a wait with a
random spread between two requests, a daily count, and a longer wait after a refusal. Its
state is a row of ``host_budgets``, so it holds across runs and restarts.

Nobody knows how many requests a site accepts, so the wait adapts: each refusal doubles it,
and each accepted request brings it back a little (``gap_factor``).

Posting pages read in the signed-in JobPilot Chrome have a budget of their own, in a second
row per site (``signed_in_key``): its own wait and daily count, and one long stop when the
site objects. It does not adapt: after an objection nothing is read there for a day.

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
# The adapting wait. A refusal multiplies the wait between two requests by GAP_GROWTH; the
# widened wait is never longer than MAX_ADAPTED_GAP_S, or than the configured wait when that
# is longer. Each accepted request takes GAP_STEP off the factor, down to 1: a single
# refusal is forgotten after 1 / GAP_STEP = 50 accepted requests, about two search cycles.
# The step is small on purpose: the pace comes back to the one that was refused only
# slowly, so a site with a fixed limit refuses rarely (docs/architecture/job-discovery.md).
GAP_GROWTH = 2.0
GAP_STEP = 0.02
MAX_ADAPTED_GAP_S = 3600.0
# The key of a site's signed-in reads is the site's key with this after it.
SIGNED_IN = "#signed-in"
# After the site objected to a signed-in read, none is made for this long.
SIGNED_IN_STOP_S = 86400.0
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
    """The site may not be asked now. ``until`` is the earliest time to try again (naive UTC).

    ``kind`` says why, for code: ``refused``, ``gap``, ``daily`` or ``busy``.
    """

    def __init__(self, host: str, until: datetime, reason: str, kind: str = "gap") -> None:
        super().__init__(f"{host}: {reason}")
        self.host, self.until, self.reason, self.kind = host, until, reason, kind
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


def signed_in_key(url_or_host: str) -> str:
    """The key of the budget for posting pages of this site read in the signed-in Chrome."""
    host = site_key(url_or_host) if "://" in url_or_host else url_or_host
    return host if host.endswith(SIGNED_IN) else host + SIGNED_IN


@dataclass(frozen=True)
class _Pace:
    """The limits of one budget row."""

    low: float  # the wait between two requests is drawn between low and high, in seconds
    high: float
    daily: int
    backoff: float  # the first silence after a refusal without Retry-After
    backoff_max: float
    adapts: bool  # whether refusals widen the wait between two requests

    @property
    def factor_max(self) -> float:
        """The largest factor: the widened wait stays inside MAX_ADAPTED_GAP_S."""
        if not self.adapts or self.high <= 0:
            return 1.0
        return max(1.0, MAX_ADAPTED_GAP_S / self.high)


def _pace(host: str) -> _Pace:
    if host.endswith(SIGNED_IN):
        low, high = settings.CHROME_READ_GAP_SECONDS
        return _Pace(
            float(low), float(high), settings.CHROME_READ_DAILY,
            SIGNED_IN_STOP_S, SIGNED_IN_STOP_S, adapts=False,
        )
    low, high = settings.BOARD_GAP_SECONDS
    return _Pace(
        float(low), float(high), settings.BOARD_DAILY_REQUESTS,
        float(settings.BOARD_BACKOFF_SECONDS), float(settings.BOARD_BACKOFF_MAX_SECONDS),
        adapts=True,
    )


def _factor(row: HostBudget, pace: _Pace) -> float:
    """The row's factor, inside its limits whatever is stored or configured now."""
    return min(max(float(row.gap_factor or 1.0), 1.0), pace.factor_max)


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
    pace = _pace(row.host)
    # The longest wait a grant can have set: the factor was one step larger before the
    # last accepted answer.
    high = timedelta(seconds=pace.high * min(_factor(row, pace) + GAP_STEP, pace.factor_max))
    slack = timedelta(seconds=60)
    changed = False
    if row.last_request_at is not None and row.last_request_at > now + slack:
        row.last_request_at, row.next_allowed_at, changed = now, now + high, True
    if row.next_allowed_at is not None and row.next_allowed_at > now + high + slack:
        row.next_allowed_at, changed = now + high, True
    block = timedelta(seconds=row.block_seconds)
    if row.blocked_until is not None and row.blocked_until > now + block + slack:
        row.blocked_until, changed = now + block, True
    stop = timedelta(seconds=max(float(row.block_seconds), pace.backoff_max))
    if row.stopped_until is not None and row.stopped_until > now + stop + slack:
        row.stopped_until, changed = now + stop, True
    if row.day is not None and row.day > now.date():
        row.day, changed = now.date(), True  # keep the count: these requests were made
    return changed


def _refusal(row: HostBudget, now: datetime) -> BudgetWait | None:
    """Why ``row`` allows no request at ``now``, or None."""
    if row.stopped_until is not None and row.stopped_until > now:
        # A durable site-level stop (an objection). It outranks the adaptive back-off, and a
        # successful request never clears it (:func:`settle`): only :func:`resume` or its own
        # expiry lifts it.
        return BudgetWait(
            row.host, row.stopped_until, f"refused ({row.last_note or 'a stop'})", "refused"
        )
    if row.blocked_until is not None and row.blocked_until > now:
        return BudgetWait(
            row.host, row.blocked_until, f"refused ({row.last_note or 'refusal'})", "refused"
        )
    if row.next_allowed_at is not None and row.next_allowed_at > now:
        return BudgetWait(row.host, row.next_allowed_at, "the wait between two requests")
    if row.boot_id == _BOOT_ID and row.mono_at is not None:
        # The wall clock says "now" before the time has passed: it was moved forward.
        left = (row.mono_wait or 0.0) - (_monotonic() - row.mono_at)
        if left > 0:
            reason, kind = "the wait between two requests", "gap"
            if row.blocked_until is not None:  # the last answer was a refusal
                reason, kind = f"refused ({row.last_note or 'refusal'})", "refused"
            return BudgetWait(row.host, now + timedelta(seconds=left), reason, kind)
    if row.day == now.date() and row.day_count >= _pace(row.host).daily:
        tomorrow = datetime.combine(now.date() + timedelta(days=1), datetime.min.time())
        return BudgetWait(row.host, tomorrow, "the daily number of requests is reached", "daily")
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
            return BudgetWait(host, _now(), "the budget is in use", "busy")
        return None if row is None else _refusal(row, _now())


async def reserve(url: str, kind: str = "search", *, signed_in: bool = False) -> Ticket:
    """Grant one request to the site of ``url`` or raise :class:`BudgetWait`.

    The grant is written before the request leaves, with the next allowed time, so a second
    caller, another run or a restart finds it. ``kind`` is ``search`` or ``enrich``.
    ``signed_in``: the page is read in the signed-in JobPilot Chrome, which has a budget of
    its own (:func:`signed_in_key`).
    """
    host = signed_in_key(url) if signed_in else site_key(url)
    pace = _pace(host)
    async with _locks.setdefault(host, asyncio.Lock()), AsyncSessionLocal() as db:
        try:
            row = await _load(db, host, create=True)
            assert row is not None
            now = _now()
            refusal = _refusal(row, now)
            if refusal is not None:
                raise refusal
            low = pace.low
            # Refusals have widened the wait by the row's factor.
            gap = _rng.uniform(pace.low, pace.high) * _factor(row, pace)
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
                raise BudgetWait(
                    host, now + timedelta(seconds=low), "another request was first", "busy"
                )
            await db.commit()
        except OperationalError as exc:  # another writer holds the database
            await db.rollback()
            raise BudgetWait(
                host, _now() + timedelta(seconds=pace.low), "the budget is in use", "busy"
            ) from exc
        return Ticket(host, gap, kind)


async def settle(
    ticket: Ticket,
    *,
    refused: bool,
    retry_after: float | None = None,
    note: str = "",
    answered: bool = True,
    stop: bool = False,
) -> datetime | None:
    """Record the answer to a granted request. Returns the time until which a refusing site
    is left alone, else None.

    The wait before the next request counts from the answer, not from the request. After a
    refusal the site is left alone for ``Retry-After``; without one, and at each further
    refusal in a row, for the back-off, doubled each time. Only an accepted answer to the
    same kind of request ends the doubling: a search page that is accepted does not forgive
    a refused posting page, and a request without an answer (``answered=False``) forgives
    nothing.

    A refusal also doubles the wait between two later requests to the site, up to
    ``MAX_ADAPTED_GAP_S``; each accepted answer, of either kind, narrows it by a small step.
    A site's signed-in reads do not adapt: an objection stops them for ``SIGNED_IN_STOP_S``.

    ``stop`` records the refusal as a durable site-level stop (``HostBudget.stopped_until``):
    it survives a restart and no later successful settlement clears it; only :func:`resume`
    or its own expiry does.
    """
    pace = _pace(ticket.host)
    async with _locks.setdefault(ticket.host, asyncio.Lock()), AsyncSessionLocal() as db:
        row = await _load(db, ticket.host, create=True)
        assert row is not None
        now = _now()
        if row.stopped_until is not None and row.stopped_until > now and not refused:
            # A durable site-level stop is in force: no ordinary settlement, answered or not,
            # may shorten, forgive or clear it (``_refusal`` enforces it). Only ``resume``
            # lifts it early, and its own expiry ends it.
            row.revision += 1
            await db.commit()
            return row.stopped_until
        row.revision += 1
        row.boot_id, row.mono_at, row.mono_wait = _BOOT_ID, _monotonic(), ticket.gap
        row.last_note = note[:200] or None
        row.next_allowed_at = max(row.next_allowed_at or now, now + timedelta(seconds=ticket.gap))
        until = None
        if refused:
            repeats = row.block_count
            # Never shorter than a minute or than the gap, whatever the setting says.
            base = max(pace.backoff, pace.high, 60.0)
            ceiling = max(pace.backoff_max, base)
            if retry_after is not None and repeats == 0:
                wait = max(retry_after, pace.high)
            else:
                doubled = base * 2 ** min(repeats - (retry_after is not None), 20)
                wait = max(retry_after or 0.0, min(doubled, ceiling))
            until = now + timedelta(seconds=wait)
            row.blocked_until, row.block_seconds = until, int(wait) + 1
            row.block_count, row.block_kind = repeats + 1, ticket.kind
            row.mono_wait = max(wait, ticket.gap)  # the refusal also holds on the other clock
            row.gap_factor = min(_factor(row, pace) * GAP_GROWTH, pace.factor_max)
            if stop:
                row.stopped_until = until  # a durable objection, apart from the back-off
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
            row.gap_factor = max(1.0, _factor(row, pace) - GAP_STEP)
        await db.commit()
        return until


async def resume(url_or_host: str) -> None:
    """Lift a durable site-level stop (:func:`settle` with ``stop``) and the adaptive
    back-off, so the site may be asked again. This and the stop's own expiry are the only
    things that clear it; an ordinary successful request does not."""
    host = site_key(url_or_host) if "://" in url_or_host else url_or_host
    async with _locks.setdefault(host, asyncio.Lock()), AsyncSessionLocal() as db:
        row = await _load(db, host, create=False)
        if row is None:
            return
        row.revision += 1
        row.stopped_until = None
        row.blocked_until = None
        row.block_count, row.block_seconds, row.block_kind = 0, 0, None
        row.gap_factor = 1.0
        # The owner asked for the site now: the leftover wait between two requests is dropped
        # as well, so the next request is not held back by the stop that was just lifted.
        row.next_allowed_at = None
        row.mono_at, row.mono_wait = None, None
        await db.commit()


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
    """Posting pages asked for today with signed-out requests, over all sites."""
    async with AsyncSessionLocal() as db:
        rows = (
            (
                await db.execute(
                    select(HostBudget.day_enriched).where(
                        HostBudget.day == _now().date(),
                        HostBudget.host.not_like("%" + SIGNED_IN),
                    )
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
    "SIGNED_IN",
    "BudgetWait",
    "Ticket",
    "charge",
    "enriched_today",
    "reserve",
    "resume",
    "retry_after_seconds",
    "settle",
    "signed_in_key",
    "site_key",
    "snapshot",
    "waits",
]
