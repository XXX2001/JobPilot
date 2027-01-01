"""One request budget per job site, for signed-out page requests.

Search pages and posting pages of a site share it. A request needs a grant
(:func:`reserve`); the answer is reported with :func:`settle`. The budget keeps a wait with a
random spread between two requests, a daily count, and a longer wait after a refusal. Its
state is a row of ``host_budgets``, so it holds across runs and restarts.

Nobody knows how many requests a site accepts, so the wait adapts: each refusal doubles it,
and each accepted request brings it back a little (``gap_factor``).

Pages read in the signed-in JobPilot Chrome have a budget of their own, in a second row per
site (``signed_in_key``). It does not adapt: after an objection nothing is read there for a day,
and the site is not asked signed out either. The public interfaces of the application systems
(``public_key``) are made to be asked by programs: a row per host, with a gap of seconds.

Nothing here hides a request: when a site refuses, JobPilot stops asking it and waits.
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import random
import time
import uuid
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from sqlalchemy import func, select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.exc import OperationalError

from backend.config import settings
from backend.database import AsyncSessionLocal
from backend.models.job import HostBudget
from backend.utils.time import naive_utc_now

logger = logging.getLogger(__name__)

Kind = Literal["search", "enrich"]  # a results page, a posting page

MAX_RETRY_AFTER_S = 7 * 86400
# A refusal multiplies the wait between two requests by GAP_GROWTH, up to MAX_ADAPTED_GAP_S.
# Each accepted request takes GAP_STEP off the factor: a refusal is forgotten after 50 of them,
# about two search cycles. The step is small on purpose: the refused pace comes back slowly, so
# a site with a fixed limit refuses rarely (docs/architecture/job-discovery.md).
GAP_GROWTH = 2.0
GAP_STEP = 0.02
MAX_ADAPTED_GAP_S = 3600.0
SIGNED_IN = "#signed-in"  # after the site's key: the key of its signed-in reads
SIGNED_IN_STOP_S = 86400.0  # nothing is opened in the owner's session this long after an objection
# What the reader notes when it stops because it cannot read the pages. The site objected to
# nothing, so such a stop holds the reader alone: a new layout must not stop the applications.
UNREADABLE: Mapping[Kind, str] = {
    "enrich": "pages without a description", "search": "unknown pages"}
PUBLIC = "#public"  # after a host: the key of its public interface
PUBLIC_GAP_S = (2.0, 5.0)
PUBLIC_DAILY = 20_000  # all boards of one application system together, each every few minutes
# Second-level names that are part of a public suffix ("indeed.co.uk").
_SUFFIX_PARTS = frozenset({"co", "com", "org", "net", "gov", "ac", "edu"})
# One company, one budget: these boards answer on a domain per country.
_FAMILIES = ("google", "indeed", "glassdoor", "linkedin")
_SLACK = timedelta(seconds=60)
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
    Returned by :func:`waits` and :func:`held`, raised by :func:`reserve`."""

    def __init__(
        self, host: str, until: datetime, reason: str,
        kind: Literal["refused", "gap", "daily", "busy"] = "gap", note: str = "",
    ) -> None:
        super().__init__(f"{host}: {reason}")
        self.note = note  # of a refusal: what the site answered
        self.host, self.until, self.reason, self.kind = host, until, reason, kind
        # Read when raised, on the budget's own clock.
        self.seconds = max(0.0, (until - _now()).total_seconds())


@dataclass(frozen=True)
class Ticket:
    """A granted request."""

    host: str
    gap: float  # the drawn wait before the next request, in seconds
    kind: Kind


def _now() -> datetime:
    return naive_utc_now()


def _monotonic() -> float:
    """Seconds on a clock that nobody can set. Where the system has one, the clock that also
    runs while the computer is suspended: a night asleep is time that has passed."""
    try:
        return time.clock_gettime(time.CLOCK_BOOTTIME)
    except (AttributeError, OSError):
        return time.monotonic()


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
    """The key of the budget for the pages of this site read in the signed-in Chrome."""
    return _key(url_or_host) + SIGNED_IN


def public_key(url: str) -> str:
    """The key of the budget for the public interface at this host."""
    return (urlsplit(url).hostname or "").lower().rstrip(".") + PUBLIC


def _key(url_or_host: str) -> str:
    return site_key(url_or_host) if "://" in url_or_host else url_or_host


@dataclass(frozen=True)
class _Pace:
    """The limits of one budget row."""

    low: float  # the wait between two requests is drawn between low and high, in seconds
    high: float
    daily: int
    backoff: float  # the first silence after a refusal without Retry-After
    backoff_max: float
    factor_max: float  # how far refusals widen the wait between two requests


def _pace(host: str) -> _Pace:
    if host.endswith(SIGNED_IN):
        low, high = settings.CHROME_READ_GAP_SECONDS
        return _Pace(low, high, settings.CHROME_READ_DAILY, SIGNED_IN_STOP_S, SIGNED_IN_STOP_S, 1.0)
    public = host.endswith(PUBLIC)
    low, high = PUBLIC_GAP_S if public else settings.BOARD_GAP_SECONDS
    # Never shorter than a minute or than the gap, whatever the setting says.
    backoff = float(max(settings.BOARD_BACKOFF_SECONDS, high, 60))
    return _Pace(
        low, high, PUBLIC_DAILY if public else settings.BOARD_DAILY_REQUESTS, backoff,
        max(settings.BOARD_BACKOFF_MAX_SECONDS, backoff),
        max(1.0, MAX_ADAPTED_GAP_S / high) if high > 0 else 1.0,
    )


def _factor(row: HostBudget, pace: _Pace) -> float:
    """The row's factor, inside its limits whatever is stored or configured now."""
    return min(max(row.gap_factor or 1.0, 1.0), pace.factor_max)


def retry_after_seconds(
    headers: Mapping[str, str] | None, now: datetime | None = None
) -> float | None:
    """The ``Retry-After`` of an answer in seconds (a number or an HTTP date), else None."""
    value = next(
        (str(text).strip() for name, text in (headers or {}).items()
         if name.lower() == "retry-after"), "")
    try:
        seconds = float(value)
    except ValueError:
        try:
            when = parsedate_to_datetime(value)
        except (TypeError, ValueError):
            return None
        if when.tzinfo is not None:
            when = when.astimezone(UTC).replace(tzinfo=None)
        seconds = (when - (now or _now())).total_seconds()
    return min(seconds, MAX_RETRY_AFTER_S) if seconds >= 0 else 0.0


def _repair_clock(row: HostBudget, now: datetime) -> None:
    """A stored time further ahead than any wait this module sets means that the clock was set
    back. Start again from now, so that the site is neither asked early nor left alone for ever."""
    pace = _pace(row.host)
    # The longest wait a grant can have set: the factor was one step larger before the last
    # accepted answer.
    high = timedelta(seconds=pace.high * min(_factor(row, pace) + GAP_STEP, pace.factor_max))
    block = timedelta(seconds=row.block_seconds)
    if row.last_request_at is not None and row.last_request_at > now + _SLACK:
        row.last_request_at, row.next_allowed_at = now, now + high
    if row.next_allowed_at is not None and row.next_allowed_at > now + high + _SLACK:
        row.next_allowed_at = now + high
    if row.blocked_until is not None and row.blocked_until > now + block + _SLACK:
        row.blocked_until = now + block
    if row.day is not None and row.day > now.date():
        row.day = now.date()  # keep the count: these requests were made


def held(row: HostBudget) -> BudgetWait | None:
    """Why ``row`` allows no request now, or None."""
    now, blocked = _now(), row.blocked_until
    note = row.last_note or "refusal"
    refused = f"refused ({note})"
    if blocked is not None and blocked > now:
        return BudgetWait(row.host, blocked, refused, "refused", note)
    if row.day == now.date() and row.day_count >= _pace(row.host).daily:
        tomorrow = datetime.combine(now.date() + timedelta(days=1), datetime.min.time())
        return BudgetWait(row.host, tomorrow, "the daily number of requests is reached", "daily")
    until = row.next_allowed_at
    if until is None or until <= now:
        if row.boot_id != _BOOT_ID or row.mono_at is None:
            return None
        # The wall clock may say "now" before the time has passed: it was moved forward.
        left = (row.mono_wait or 0.0) - (_monotonic() - row.mono_at)
        if left <= 0:
            return None
        until = now + timedelta(seconds=left)
        if blocked is not None:  # the last answer was a refusal
            return BudgetWait(row.host, until, refused, "refused", note)
    return BudgetWait(row.host, until, "the wait between two requests")


@asynccontextmanager
async def _row(host: str) -> AsyncIterator[HostBudget]:
    """The site's row, for one writer at a time. Saved when the block ends, also by a raise."""
    async with _locks.setdefault(host, asyncio.Lock()), AsyncSessionLocal() as db:
        await db.execute(insert(HostBudget).values(host=host).on_conflict_do_nothing())
        row = (await db.scalars(select(HostBudget).where(HostBudget.host == host))).one()
        _repair_clock(row, _now())
        try:
            yield row
        finally:
            await db.commit()


async def waits(url_or_host: str) -> BudgetWait | None:
    """Why the site of ``url_or_host`` allows no request now, or None. Grants nothing.

    An objection in the JobPilot Chrome holds the whole site back: a site that stopped the owner's
    own session must not find a request without it a moment later.
    """
    host = _key(url_or_host)
    wait = await _wait_of(host)
    if host.endswith(SIGNED_IN) or (wait is not None and wait.kind == "refused"):
        return wait
    site = site_key(f"https://{host.removesuffix(PUBLIC)}/")
    stopped = await _wait_of(site + SIGNED_IN)
    return stopped if stopped is not None and stopped.kind == "refused" else wait


async def _wait_of(host: str) -> BudgetWait | None:
    async with AsyncSessionLocal() as db:
        row = await db.get(HostBudget, host)
        if row is None:
            return None
        _repair_clock(row, _now())
        answer, repaired = held(row), db.is_modified(row)
    if repaired:  # kept: computed again at each call, the wait would never end
        async with _row(host):
            pass
    return answer


def _count(row: HostBudget, now: datetime, gap: float) -> None:
    """One request is on its way: it counts for the day, and the wait starts."""
    if row.day != now.date():
        row.day, row.day_count, row.day_enriched = now.date(), 0, 0
    row.day_count += 1
    row.last_request_at = now
    row.next_allowed_at = max(row.next_allowed_at or now, now + timedelta(seconds=gap))


def _start_wait(row: HostBudget, seconds: float) -> None:
    """The same wait on the clock that cannot be set."""
    row.boot_id, row.mono_at, row.mono_wait = _BOOT_ID, _monotonic(), seconds


async def reserve(
    url: str, kind: Kind = "search", *, signed_in: bool = False, public: bool = False
) -> Ticket:
    """Grant one request to the site of ``url`` or raise :class:`BudgetWait`.

    The grant is written before the request leaves, with the next allowed time, so a second
    caller or a restart finds it. ``signed_in``: the page is read in the signed-in JobPilot
    Chrome, which has a budget of its own. ``public``: the address is a public interface.
    """
    host = signed_in_key(url) if signed_in else public_key(url) if public else site_key(url)
    pace = _pace(host)
    if (stopped := await waits(host)) is not None and stopped.kind == "refused":
        raise stopped
    try:
        async with _row(host) as row:
            if (wait := held(row)) is not None:
                raise wait
            gap = _rng.uniform(pace.low, pace.high) * _factor(row, pace)
            _count(row, _now(), gap)
            _start_wait(row, gap)
            row.day_enriched += kind == "enrich"
            row.last_kind = kind
    except OperationalError as exc:  # another writer holds the database
        raise BudgetWait(
            host, _now() + timedelta(seconds=pace.low), "the budget is in use", "busy") from exc
    return Ticket(host, gap, kind)


async def settle(
    ticket: Ticket, *, refused: bool, retry_after: float | None = None, note: str = "",
    answered: bool = True,
) -> datetime | None:
    """Record the answer to a granted request. Returns until when a refusing site is left alone,
    else None.

    The wait before the next request counts from the answer. After a refusal the site is left
    alone for ``Retry-After``; without one, and at each further refusal in a row, for the
    back-off, doubled each time. Only an accepted answer to the same kind of request ends the
    doubling: a search page that is accepted does not forgive a refused posting page. A request
    without an answer (``answered=False``) forgives nothing, and no answer shortens a stop that
    is in force.
    """
    pace = _pace(ticket.host)
    async with _row(ticket.host) as row:
        now = _now()
        if not refused and row.blocked_until is not None and row.blocked_until > now:
            return row.blocked_until
        _start_wait(row, ticket.gap)
        objected = row.blocked_until is not None and row.blocked_until > now and (
            row.last_note not in UNREADABLE.values())
        if not (objected and note in UNREADABLE.values()):  # An objection in force stays one.
            row.last_note = note[:200] or None
        row.next_allowed_at = max(row.next_allowed_at or now, now + timedelta(seconds=ticket.gap))
        if refused:
            return _block(row, pace, ticket, retry_after)
        if answered:
            row.blocked_until = None
            if row.block_kind in (None, ticket.kind):
                row.block_count, row.block_seconds, row.block_kind = 0, 0, None
            row.gap_factor = max(1.0, _factor(row, pace) - GAP_STEP)
        return None


def _block(row: HostBudget, pace: _Pace, ticket: Ticket, retry_after: float | None) -> datetime:
    """Leave the site alone, and ask it half as often afterwards."""
    repeats = row.block_count
    if retry_after is not None and repeats == 0:
        wait = max(retry_after, pace.high)
    else:
        doubled = pace.backoff * 2 ** min(repeats - (retry_after is not None), 20)
        wait = max(retry_after or 0.0, min(doubled, pace.backoff_max))
    until = _now() + timedelta(seconds=wait)
    row.blocked_until, row.block_seconds = until, int(wait) + 1
    row.block_count, row.block_kind = repeats + 1, ticket.kind
    row.gap_factor = min(_factor(row, pace) * GAP_GROWTH, pace.factor_max)
    _start_wait(row, max(wait, ticket.gap))
    logger.warning("%s refused a request (%s): no request before %s UTC",
                   row.host, row.last_note or "refusal", until.strftime("%Y-%m-%d %H:%M"))
    return until


async def _visited(host: str, gap: float) -> None:
    """Count a page that was opened without a grant. It is never refused."""
    async with _row(host) as row:
        longer = held(row)
        _count(row, _now(), gap)
        if longer is None or longer.seconds < gap:
            _start_wait(row, gap)


async def charge(ticket: Ticket, final_url: str) -> None:
    """A granted request was redirected to another site: that site was asked too, so its
    wait starts now. Nothing is checked, because the request has already been made."""
    try:
        host = site_key(final_url)
    except ValueError:
        return
    if host != ticket.host:
        await _visited(host, ticket.gap)


# ── The owner's account on a site, which the reader and the forms share ──


async def form_visit(site: str) -> None:
    """A form opens a page of this site in the owner's session. The reader waits after it,
    and it counts for the day; the day's number of reads never stops a form."""
    host = signed_in_key(site)
    pace = _pace(host)
    await _visited(host, _rng.uniform(pace.low, pace.high))


async def form_refused(site: str, note: str) -> None:
    """A form met an objection of this site: the same stop as after a read."""
    await settle(Ticket(signed_in_key(site), 0.0, "enrich"), refused=True, note=note)


async def objection(site: str) -> BudgetWait | None:
    """The stop that holds because this site objected to a page in the owner's session."""
    wait = await waits(signed_in_key(site))
    if wait is None or wait.kind != "refused" or wait.note in UNREADABLE.values():
        return None
    return wait


async def enriched_today() -> int:
    """Posting pages asked for today with signed-out requests, over all sites."""
    async with AsyncSessionLocal() as db:
        return await db.scalar(select(func.sum(HostBudget.day_enriched)).where(
            HostBudget.day == _now().date(), HostBudget.host.not_like("%#%"))) or 0


async def snapshot() -> dict[str, HostBudget]:
    """Every site's budget row, by its key."""
    async with AsyncSessionLocal() as db:
        return {row.host: row for row in await db.scalars(select(HostBudget))}
