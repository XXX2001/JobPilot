"""Routes for the sites that are searched: the known boards and the owner's own addresses."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from sqlalchemy import select

from backend.api.deps import DBSession
from backend.browser import saved_sessions
from backend.models.job import JobSource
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


class CustomSiteCreate(BaseModel):
    name: str
    url: str
    display_name: str | None = None


class CustomSiteDeleteResponse(BaseModel):
    deleted: int


def _custom(row: JobSource) -> CustomSiteOut:
    shown = (row.config or {}).get("display_name") or row.name
    return CustomSiteOut(
        id=row.id, name=row.name, display_name=shown, url=row.url, enabled=row.enabled
    )


@router.get("/custom-sites")
async def get_custom_sites(db: DBSession) -> list[CustomSiteOut]:
    return [
        _custom(row)
        for row in await db.scalars(select(JobSource).where(JobSource.type.in_(_CUSTOM)))
    ]


@router.post("/custom-sites")
async def add_custom_site(body: CustomSiteCreate, db: DBSession) -> CustomSiteOut:
    url = sanitize_url(body.url)
    if not url:
        raise HTTPException(
            400, "Invalid URL: only http(s) URLs to a public host are allowed."
        )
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
    return _custom(row)


@router.delete("/custom-sites/{site_id}")
async def delete_custom_site(site_id: int, db: DBSession) -> CustomSiteDeleteResponse:
    row = await db.get(JobSource, site_id)
    if row is None or row.type not in _CUSTOM:
        raise HTTPException(404, "Custom site not found")
    await db.delete(row)
    await db.commit()
    return CustomSiteDeleteResponse(deleted=site_id)
