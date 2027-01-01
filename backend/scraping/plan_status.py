"""Where the paced search stands, in numbers and in one line of text per board."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from backend.applier import autopilot
from backend.config import settings
from backend.database import AsyncSessionLocal
from backend.matching.prefs import load_prefs
from backend.scraping import budget, chrome_reader, jobs_left, readings
from backend.utils.time import naive_utc_now

if TYPE_CHECKING:
    from backend.scraping.chrome_reader import Hold
    from backend.scraping.plan import PacedSearch, Search


@dataclass
class PlanStatus:
    """Where the plan stands, for the status route and the status texts."""

    waiting: int = 0  # searches that wait
    done: int = 0  # fetched and read since they were last asked for
    failed: int = 0  # given up for this cycle: no answer three times, or a page not read
    found: int = 0  # jobs on those pages
    new: int = 0  # new matches from those pages
    to_read: int = 0  # matches whose description can still be read
    read_today: int = 0  # posting pages asked for today, read or not
    next_at: datetime | None = None  # naive UTC: the earliest next request
    text: str = ""

    @property
    def progress(self) -> float:
        asked = self.done + self.waiting
        return round(self.done / asked, 2) if asked else 1.0


@dataclass
class _Board:
    """The searches of one board, by where they stand."""

    name: str
    site: str
    done: int = 0
    failed: int = 0
    signed_out: int = 0  # wait for a signed-out request
    in_chrome: list[Search] = field(default_factory=list["Search"])  # wait for the Chrome
    held: int = 0  # wait for the jobs already found
    to_read: int = 0  # posting pages

    @property
    def counts(self) -> str:
        asked = self.done + self.failed + self.signed_out + len(self.in_chrome) + self.held
        if not asked:
            return "searched in the next round"
        text = f"{self.done} of {_count(asked, 'search', 'es')} done"
        return text + (f", {self.failed} failed (asked again at the next scan)" * bool(self.failed))


def _count(number: int, word: str, ending: str = "s") -> str:
    return f"{number} {word}{ending * (number != 1)}"


def local_time(when: datetime) -> str:
    """A stored naive-UTC time in the computer's time zone."""
    local = when.replace(tzinfo=UTC).astimezone()
    today = datetime.now().astimezone().date()
    return local.strftime("%H:%M" if local.date() == today else "%d %b %H:%M")


def _signed_out_text(board: _Board, wait: budget.BudgetWait | None) -> str:
    match wait:
        case None:
            return f"{board.name} allows few requests: {board.counts}, next within a minute"
        case budget.BudgetWait(kind="refused"):
            said = wait.reason.replace("refused", "refused a request", 1)
            return (f"{board.name} {said}, nothing is sent to it before "
                    f"{local_time(wait.until)}: {board.counts}")
        case budget.BudgetWait(kind="daily"):
            return (f"{board.name}: the day's {settings.BOARD_DAILY_REQUESTS} requests are used, "
                    f"it continues after {local_time(wait.until)}: {board.counts}")
        case _:
            return (f"{board.name} allows few requests: {board.counts}, "
                    f"next at {local_time(wait.until)}")


def _search_time(name: str) -> str:
    """When the day's searches of this board run in the signed-in Chrome."""
    clock = chrome_reader.local_now()
    if chrome_reader.search_hours(name, clock):
        return "under way in the JobPilot Chrome"
    start = chrome_reader.search_start(name, clock.date())
    if clock < start:
        return f"in the JobPilot Chrome from {start:%H:%M}"
    start = chrome_reader.search_start(name, clock.date() + timedelta(days=1))
    return f"in the JobPilot Chrome from tomorrow {start:%H:%M}"


def _chrome_text(plan: PacedSearch, board: _Board, hold: Hold | None) -> list[str]:
    """What the owner has to know about this board in the signed-in Chrome."""
    if hold is not None and hold.kind == "stopped" and hold.until:
        return [f"{board.name} {hold.why} in the JobPilot Chrome: nothing is opened there before "
                f"{local_time(hold.until)}"]
    searches = _count(len(board.in_chrome), "search", "es")
    if hold is not None and hold.kind == "away":
        waiting = [searches] * bool(board.in_chrome) + ["postings"] * bool(board.to_read)
        return [f"{board.name} {' and '.join(waiting)} wait for the JobPilot Chrome: {hold.why}"
                ] * bool(waiting)
    texts: list[str] = []
    if board.in_chrome:
        unread = plan.unreadable(board.in_chrome[0])
        when = _search_time(board.in_chrome[0].source.name)
        texts.append(f"{searches} {'held back: the pages cannot be read now' if unread else when}")
    if board.to_read:
        pace = ""
        if hold is not None and hold.until:
            pace = f", {hold.why or 'next at ' + local_time(hold.until)}"
        texts.append(f"{board.name} postings are read in the JobPilot Chrome{pace}")
    return texts


def _too_late_today(search: Search) -> bool:
    """Whether its hours in the Chrome are over, so that tomorrow it is left over."""
    clock, name = chrome_reader.local_now(), search.source.name
    return search.in_chrome and not chrome_reader.search_hours(name, clock) and (
        clock >= chrome_reader.search_start(name, clock.date()))


def _add(status: PlanStatus, board: _Board, search: Search, *, jobs_first: bool) -> None:
    item = search.item
    if item.pending:
        status.waiting += 1
        if jobs_first and (search.left_over or _too_late_today(search)):
            board.held += 1
        elif search.in_chrome:
            board.in_chrome.append(search)
        else:
            board.signed_out += 1
    elif item.last_error:
        status.failed += 1
        board.failed += 1
    elif item.requested_at and item.last_fetched_at and item.last_fetched_at >= item.requested_at:
        status.done += 1
        board.done += 1
        status.found += item.last_found or 0
        status.new += item.last_new or 0


async def _say(
    plan: PacedSearch, board: _Board, *, may_read: bool
) -> tuple[list[str], list[datetime]]:
    """What is said about one board, and when it may be asked again."""
    in_chrome = plan.chrome.allowed(f"https://{board.site}/")
    texts, times = [f"{board.name}: {board.counts}"], list[datetime]()
    held = f"{_count(board.held, 'search', 'es')} wait{'s' * (board.held == 1)}"
    if board.signed_out or (board.to_read and may_read and not in_chrome):
        wait = await budget.waits(board.site)
        texts = [_signed_out_text(board, wait)]
        times += [wait.until] if wait else []
    if in_chrome:
        hold = await plan.chrome.hold(f"https://{board.site}/")
        texts += _chrome_text(plan, board, hold)
        if board.to_read and hold and hold.kind == "pace" and hold.until:
            times.append(hold.until)
    return texts + [held] * bool(board.held), times


async def status(plan: PacedSearch) -> PlanStatus:
    out = PlanStatus()
    if not settings.SCRAPLING_ENABLED:
        out.text = "The job boards are not searched: SCRAPLING_ENABLED is off."
        return out
    found: dict[int, _Board] = {}
    left = await jobs_left.count(plan.readings)
    for search in sorted(await plan.searches(), key=lambda s: s.item.id):
        board = found.setdefault(
            search.source.id, _Board(search.name, search.site))
        _add(out, board, search, jobs_first=bool(left))
    async with AsyncSessionLocal() as db:
        prefs = await load_prefs(db)
        asleep = await autopilot.asleep(db)
        repeats = (await autopilot.load(db)).repeat_hours > 0
        enough = (await readings.demand(db, prefs)).why_enough
        to_read = {s: len(rows) for s, rows in (await plan.readings.candidates(db, prefs)).items()}
    out.to_read = sum(to_read.values())
    budgets = await budget.snapshot()
    out.read_today = sum(
        r.day_enriched for r in budgets.values() if r.day == naive_utc_now().date())
    used_up = await budget.enriched_today() >= settings.ENRICH_DAILY_MAX
    parts = ["Automation is off"] * asleep
    times: list[datetime] = []
    for board in found.values():
        board.to_read = 0 if enough else to_read.get(board.site, 0)
        texts, waits = await _say(plan, board, may_read=not used_up)
        parts += texts
        times += waits
    out.next_at = min(times, default=None)
    parts.append(
        f"{_count(out.found, 'job')} found, {_count(out.new, 'new match', 'es')}" if found
        else "No board search is planned: add a search keyword and enable a job board")
    if out.to_read or out.read_today:
        signed_out = any(board.to_read for board in found.values()
                         if not plan.chrome.allowed(f"https://{board.site}/"))
        why = (f" (none is read while {enough})" if enough and out.to_read
               else " (the day's number is reached)" if signed_out and used_up else "")
        parts.append(f"{_count(out.read_today, 'posting page')} asked for today, "
                     f"{_count(out.to_read, 'match', 'es')} without a description{why}")
    if left and (repeats and found and not out.waiting or any(b.held for b in found.values())):
        parts.append(left.text)
    out.text = "; ".join(parts) + "."
    return out
