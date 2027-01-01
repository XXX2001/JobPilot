"""Routes for the mail linked to applications."""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict
from sqlalchemy import func, select

from backend.api.deps import DBSession
from backend.models.application import Application
from backend.models.gmail import ApplicationCorrespondence as Link
from backend.models.gmail import GmailMessage
from backend.utils.time import utc_now

router = APIRouter(prefix="/api/correspondence", tags=["correspondence"])


class CorrespondenceItemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    gmail_message_id: str
    gmail_thread_id: str
    from_address: str
    subject: str | None
    snippet: str | None
    received_at: datetime
    category: str | None
    category_confidence: float | None
    # How the mail came to its application: "manual" (the owner), or what the mailbox reader
    # went by ("sender_domain", "application_system", "related_domain", "employer_domain",
    # "thread").
    link_method: str | None = None


class CorrespondenceLinkOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    application_id: int
    message_id: int
    gmail_thread_id: str
    direction: str
    link_confidence: float
    link_method: str
    confirmed_by_user: bool


class CorrespondenceThreadOut(BaseModel):
    application_id: int
    messages: list[CorrespondenceItemOut]


class UnlinkedListOut(BaseModel):
    items: list[CorrespondenceItemOut]


class LinkBody(BaseModel):
    application_id: int
    gmail_message_id: int  # the id of our row, not Gmail's


@router.get("/unlinked")
async def list_unlinked(db: DBSession) -> UnlinkedListOut:
    found = await db.scalars(
        select(GmailMessage)
        .where(GmailMessage.id.not_in(select(Link.message_id)), GmailMessage.category != "noise")
        .order_by(GmailMessage.received_at.desc())
        .limit(200)
    )
    return UnlinkedListOut(items=[CorrespondenceItemOut.model_validate(mail) for mail in found])


@router.get("/{application_id}")
async def list_for_application(application_id: int, db: DBSession) -> CorrespondenceThreadOut:
    found = await db.execute(
        select(GmailMessage, Link.link_method)
        .join(Link, Link.message_id == GmailMessage.id)
        .where(Link.application_id == application_id)
        .order_by(GmailMessage.received_at)
    )
    return CorrespondenceThreadOut(application_id=application_id, messages=[
        CorrespondenceItemOut.model_validate(mail).model_copy(update={"link_method": method})
        for mail, method in found
    ])


@router.post("/link", status_code=201)
async def link(body: LinkBody, db: DBSession) -> CorrespondenceLinkOut:
    application = await db.get(Application, body.application_id)
    if application is None:
        raise HTTPException(404, "application not found")
    mail = await db.get(GmailMessage, body.gmail_message_id)
    if mail is None:
        raise HTTPException(404, "gmail_message not found")
    known = await db.scalar(select(Link.id).where(
        Link.application_id == application.id, Link.message_id == mail.id).limit(1))
    if known is not None:
        raise HTTPException(409, "link already exists")
    row = Link(
        application_id=application.id, message_id=mail.id, gmail_thread_id=mail.gmail_thread_id,
        direction="inbound", link_confidence=1.0, link_method="manual", confirmed_by_user=True,
    )
    db.add(row)
    application.last_correspondence_at = utc_now()
    await db.commit()
    return CorrespondenceLinkOut.model_validate(row)


@router.delete("/{link_id}", status_code=204)
async def unlink(link_id: int, db: DBSession) -> None:
    row = await db.get(Link, link_id)
    if row is None:
        raise HTTPException(404, "link not found")
    await db.delete(row)
    await db.flush()
    application = await db.get(Application, row.application_id)
    if application is not None:
        # The time of the newest link that is left; None when there is none.
        application.last_correspondence_at = await db.scalar(
            select(func.max(Link.created_at)).where(Link.application_id == application.id)
        )
    await db.commit()
