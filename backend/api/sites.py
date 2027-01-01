"""Routes for the sites that are searched: the known boards and the owner's own addresses."""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.deps import DBSession
from backend.browser import saved_sessions
from backend.models.job import JobSource, SearchPlanItem
from backend.scraping import plan_status, ways
from backend.scraping.budget import BudgetWait
from backend.scraping.plan import PacedSearch
from backend.scraping.site_prompts import SITE_CONFIGS
from backend.security.sanitizer import sanitize_url

router = APIRouter(prefix="/api/settings", tags=["settings"])

_CUSTOM = ("lab_url", "custom")


class SiteOut(BaseModel):
    name: str
    display_name: str
    type: str
    requires_login: bool
    base_url: str
    enabled: bool
    has_session: bool


class SiteToggle(BaseModel):
    enabled: bool


class SiteToggleResponse(BaseModel):
    name: str
    enabled: bool


@router.get("/sites")
async def get_sites(db: DBSession) -> list[SiteOut]:
    switched_off = set(
        await db.scalars(select(JobSource.name).where(JobSource.enabled.is_(False)))
    )
    return [
        SiteOut(
            name=site["name"],
            display_name=site["display_name"],
            type=site["type"],
            requires_login=site["requires_login"],
            base_url=site["base_url"],
            enabled=key not in switched_off,
            has_session=saved_sessions.has_session(key),
        )
        for key, site in SITE_CONFIGS.items()
    ]


@router.put("/sites/{site_name}")
async def toggle_site(site_name: str, body: SiteToggle, db: DBSession) -> SiteToggleResponse:
    site = SITE_CONFIGS.get(site_name)
    if site is None:
        raise HTTPException(404, f"Unknown site: {site_name}")
    row = await db.scalar(select(JobSource).where(JobSource.name == site_name))
    if row is None:
        row = JobSource(name=site_name, type=site["type"], url=site["base_url"])
        db.add(row)
    row.enabled = body.enabled
    await db.commit()
    return SiteToggleResponse(name=site_name, enabled=body.enabled)


class CustomSiteOut(BaseModel):
    id: int
    name: str
    display_name: str | None
    url: str | None
    enabled: bool
    #: "new": not visited yet. "asks": its jobs are on ``asks_host``, which the owner confirms.
    state: Literal["new", "visiting", "learnt", "asks", "not_learnt"] = "new"
    way: Literal["feed", "pages"] | None = None  # how JobPilot comes back
    learnt_at: datetime | None = None
    only: str = ""  # the one place that its searches are limited to, as its address says it
    asks_host: str = ""
    last_visit: datetime | None = None
    last_found: int | None = None  # jobs, over the searches of the site
    problem: str = ""


class CustomSiteCreate(BaseModel):
    name: str
    url: str
    display_name: str | None = None


class CustomSiteDeleteResponse(BaseModel):
    deleted: int


async def _custom(db: AsyncSession, row: JobSource, *, visiting: bool) -> CustomSiteOut:
    out = CustomSiteOut(
        id=row.id, name=row.name, display_name=ways.name_of(row), url=row.url,
        enabled=row.enabled, last_visit=row.last_scraped_at)
    match ways.visit_of(row.config):
        case ways.Learnt(way=way, at=at):
            searches = list(await db.scalars(
                select(SearchPlanItem).where(SearchPlanItem.source_id == row.id)))
            out.state, out.way, out.learnt_at, out.only = "learnt", way.kind, at, way.only
            found = [s.last_found for s in searches if s.last_found is not None]
            out.last_found = sum(found) if found else None
            out.problem = next((s.last_error for s in searches if s.last_error), "")
        case ways.Asks(address=address):
            out.state, out.asks_host = "asks", urlsplit(address).hostname or ""
        case ways.NotLearnt(why=why):
            out.state, out.problem = "not_learnt", why
        case None:
            pass
    if visiting:
        out.state = "visiting"
    return out


@router.get("/custom-sites")
async def get_custom_sites(request: Request, db: DBSession) -> list[CustomSiteOut]:
    plan: PacedSearch = request.app.state.search_plan
    rows = await db.scalars(select(JobSource).where(JobSource.type.in_(_CUSTOM)))
    return [await _custom(db, row, visiting=plan.visiting(row.id)) for row in rows]


@router.post("/custom-sites/{site_id}/visit")
async def visit_custom_site(
    site_id: int, request: Request, db: DBSession, confirm: bool = Query(False)
) -> CustomSiteOut:
    """Visit the site now and learn the way to its jobs, for the first time or again. It takes a
    minute or two. ``confirm``: the owner agrees to the other host that the site leads to."""
    plan: PacedSearch = request.app.state.search_plan
    row = await db.get(JobSource, site_id)
    if row is None or row.type not in _CUSTOM:
        raise HTTPException(404, "Custom site not found")
    await db.rollback()  # the visit takes minutes: no transaction stays open meanwhile
    try:
        visit = await plan.first_visit(site_id, confirmed=confirm)
    except BudgetWait as wait:
        raise HTTPException(
            429, f"The site was asked a moment ago or refused: try again at "
            f"{plan_status.local_time(wait.until)}.",
            headers={"Retry-After": str(int(wait.seconds) + 1)}) from None
    if visit is None:
        raise HTTPException(409, "A visit to this site is under way")
    await db.refresh(row)
    out = await _custom(db, row, visiting=False)
    if isinstance(visit, ways.NotLearnt):
        out.problem = visit.why  # also where an earlier visit is kept
    return out


@router.post("/custom-sites")
async def add_custom_site(body: CustomSiteCreate, db: DBSession) -> CustomSiteOut:
    url = sanitize_url(body.url)
    if not url:
        raise HTTPException(
            400, "Invalid URL: only http(s) URLs to a public host are allowed."
        )
    if await db.scalar(select(JobSource.id).where(JobSource.name == body.name)) is not None:
        raise HTTPException(409, f"{body.name} is in the list already. Remove it there first, to "
                            "add another address of it.")
    row = JobSource(
        name=body.name,
        type="lab_url",
        url=url,
        config={"display_name": body.display_name or body.name},
        enabled=True,
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return await _custom(db, row, visiting=False)


@router.delete("/custom-sites/{site_id}")
async def delete_custom_site(site_id: int, db: DBSession) -> CustomSiteDeleteResponse:
    row = await db.get(JobSource, site_id)
    if row is None or row.type not in _CUSTOM:
        raise HTTPException(404, "Custom site not found")
    await db.delete(row)
    await db.commit()
    return CustomSiteDeleteResponse(deleted=site_id)
