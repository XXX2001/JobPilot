"""The jobs found earlier that JobPilot still works on. No new search starts before they are done.

Only work that it can do by itself counts. A form left to the owner, a site that refuses at
the moment and a job that cannot be queued would hold back the searches for ever.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from sqlalchemy import func, select

from backend.applier import autopilot, prepare
from backend.applier.site_policy import may_automate, site_of
from backend.browser import choices
from backend.config import settings
from backend.database import AsyncSessionLocal
from backend.matching.prefs import load_prefs
from backend.models.assist import PrepareRequest
from backend.models.job import Job, JobMatch
from backend.monitor.judge import given
from backend.scraping import budget, readings

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from backend.scraping.readings import Readings


@dataclass(frozen=True)
class JobsLeft:
    to_read: int = 0  # a description is missing
    to_judge: int = 0
    to_apply: int = 0

    def __bool__(self) -> bool:
        return bool(self.to_read or self.to_judge or self.to_apply)

    @property
    def text(self) -> str:
        parts = [f"{number} {what}" for number, what in (
            (self.to_read, "to read"), (self.to_judge, "to judge"), (self.to_apply, "to apply to"),
        ) if number]
        return f"the next search starts after the jobs already found: {', '.join(parts)}"


async def _can_be_queued(db: AsyncSession, match_id: int) -> bool:
    link = await db.scalar(
        select(func.coalesce(func.nullif(Job.apply_url, ""), Job.url))
        .join(JobMatch, JobMatch.job_id == Job.id).where(JobMatch.id == match_id))
    return bool(link) and may_automate(link) and (
        await prepare.blocking_application(db, match_id, link) is None)


async def _answers(reader: Readings, site: str) -> bool:
    """Whether its postings get read by themselves: a daily number, a gap or a form in the Chrome
    only takes time, and a Chrome that is closed or signed out waits for the owner. Only a
    refusal, or a switch that is off, means that nobody reads them."""
    address = f"https://{site}/"
    if reader.chrome.allowed(address):
        hold = await reader.chrome.hold(address)
        return hold is None or hold.kind != "stopped"
    if not settings.SCRAPLING_ENABLED or settings.ENRICH_DAILY_MAX <= 0:
        return False
    wait = await budget.waits(site)
    return wait is None or wait.kind != "refused"


async def count(reader: Readings) -> JobsLeft:
    """Nothing is left where JobPilot does not pick the jobs itself: then the owner does."""
    async with AsyncSessionLocal() as db:
        if not (await autopilot.load(db)).picks:
            return JobsLeft()
        prefs = await load_prefs(db)
        paused = choices.paused_sites()  # until the owner signs in there
        queued = sum(site_of(url) not in paused for url in await db.scalars(
            select(PrepareRequest.apply_url).where(
                PrepareRequest.status.in_(("queued", "filling")))))
        ready = [match_id for match_id in await autopilot.candidates(db)
                 if await _can_be_queued(db, match_id)]
        undecided = (await readings.demand(db, prefs)).undecided if given(prefs.criteria) else 0
        unread = {site: len(rows) for site, rows in (await reader.candidates(db, prefs)).items()}
    to_read = sum([number for site, number in unread.items() if await _answers(reader, site)])
    return JobsLeft(to_read, undecided, queued + len(ready))
