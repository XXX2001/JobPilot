"""Routes for the password and the accounts that JobPilot uses on employers' sites."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel, SecretStr
from sqlalchemy import select

from backend.api.answers import PrivateValidationRoute
from backend.api.deps import DBSession
from backend.applier.harness import accounts
from backend.config import settings
from backend.models.user import SiteCredential, UserProfile

router = APIRouter(
    prefix="/api/settings", tags=["settings"], route_class=PrivateValidationRoute
)


class PasswordIn(BaseModel):
    password: SecretStr


class PasswordStatus(BaseModel):
    set: bool
    source: Literal["app", "env"] | None = None


@router.get("/job-site-password")
async def get_job_site_password_status(db: DBSession) -> PasswordStatus:
    profile = await db.get(UserProfile, 1)
    if profile is not None and profile.encrypted_job_site_password:
        return PasswordStatus(set=True, source="app")
    if settings.JOB_SITE_PASSWORD.get_secret_value():
        return PasswordStatus(set=True, source="env")
    return PasswordStatus(set=False)


@router.put("/job-site-password")
async def update_job_site_password(body: PasswordIn, db: DBSession) -> PasswordStatus:
    """An empty password clears the saved one."""
    if len(body.password) and not 8 <= len(body.password) <= 128:
        raise HTTPException(
            422, "Provide a password of 8–128 characters, or an empty string to clear it."
        )
    await accounts.set_job_site_password(body.password.get_secret_value())
    return await get_job_site_password_status(db)


@router.post("/job-site-password/generate")
async def generate_job_site_password(db: DBSession) -> PasswordStatus:
    """Create a strong password when none is set. It is stored encrypted and never returned."""
    if not await accounts.generate_job_site_password():
        raise HTTPException(409, "A job-site password is already set")
    return await get_job_site_password_status(db)


@router.get("/job-site-accounts")
async def get_job_site_accounts() -> list[accounts.AccountRow]:
    return await accounts.list_accounts()


@router.delete("/job-site-accounts/{key}", status_code=204)
async def delete_job_site_account(key: str, db: DBSession) -> Response:
    row = await db.scalar(
        select(SiteCredential).where(
            SiteCredential.site_name == key, SiteCredential.method.is_not(None)
        )
    )
    if row is None:
        raise HTTPException(404, "Job-site account not found")
    await db.delete(row)
    await db.commit()
    return Response(status_code=204)
