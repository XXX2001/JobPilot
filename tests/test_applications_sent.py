"""What the list of sent applications reads beside the application itself."""

from __future__ import annotations

from datetime import datetime

from backend.database import AsyncSessionLocal
from backend.models.assist import PrepareRequest
from tests.factories import (
    make_application,
    make_correspondence,
    make_gmail_message,
    make_job,
    make_job_match,
)


async def test_an_application_carries_its_form_and_its_newest_reply(test_app):
    async with AsyncSessionLocal() as db:
        job = make_job(unique=True)
        db.add(job)
        await db.flush()
        match = make_job_match(job_id=job.id)
        db.add(match)
        await db.flush()
        sent = make_application(method="auto", status="applied", job_match_id=match.id)
        db.add(sent)
        await db.flush()
        form = PrepareRequest(job_match_id=match.id, application_id=sent.id, status="closed",
                              apply_url=job.url, host="example.com", steps=4, cv_note="Base CV")
        db.add(form)
        for number, (category, day) in enumerate(
            (("rejection", 3), ("interview_invite", 2), ("ats_ack", 4), ("unknown", 5))
        ):
            mail = make_gmail_message(gmail_message_id=f"m{number}", category=category,
                                      received_at=datetime(2027, 1, day, 9))
            db.add(mail)
            await db.flush()
            db.add(make_correspondence(application_id=sent.id, message_id=mail.id))
        await db.commit()
        sent_id, form_id = sent.id, form.id
    answer = test_app.get(f"/api/applications/{sent_id}").json()
    assert (answer["request_id"], answer["steps"], answer["cv_note"]) == (form_id, 4, "Base CV")
    assert answer["reply_category"] == "rejection"
    assert answer["reply_at"].startswith("2027-01-03T09:00")
