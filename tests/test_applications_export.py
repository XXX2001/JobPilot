"""GET /api/applications/export?format=csv."""

from __future__ import annotations

import csv
import io
from datetime import datetime

from backend.database import AsyncSessionLocal
from backend.models.application import Application, ApplicationEvent
from tests.factories import make_job, make_job_match


async def test_every_application_is_a_row_with_its_job_and_its_newest_event(test_app):
    async with AsyncSessionLocal() as db:
        job = make_job(unique=True, title="Robotics, engineer", company="Éxample")
        db.add(job)
        await db.flush()
        match = make_job_match(job_id=job.id)
        db.add(match)
        await db.flush()
        sent = Application(job_match_id=match.id, method="auto", status="applied",
                           applied_at=datetime(2027, 1, 1, 8), created_at=datetime(2027, 1, 1),
                           confirmation_source="destination",
                           confirmation_evidence="Thank you for applying")
        by_hand = Application(method="manual", status="pending", created_at=datetime(2027, 1, 2))
        db.add_all([sent, by_hand])
        await db.flush()
        db.add_all([ApplicationEvent(application_id=sent.id, event_type=kind, details=kind,
                                     event_date=datetime(2027, 1, day))
                    for kind, day in (("interview", 3), ("sent", 1))])
        await db.commit()
    answer = test_app.get("/api/applications/export?format=csv")
    assert answer.headers["content-type"] == "text/csv; charset=utf-8"
    assert 'filename="jobpilot-applications-' in answer.headers["content-disposition"]
    first, second = csv.DictReader(io.StringIO(answer.text))
    assert list(first) == [
        "applied_at", "status", "method", "confirmation_source", "confirmation_evidence", "company",
        "title", "location", "salary_text",
        "job_url", "score", "ats_score", "last_event_type", "last_event_at", "last_event_details"]
    assert first["applied_at"] == "2027-01-01T08:00:00+00:00"
    assert first["confirmation_source"] == "destination"
    assert first["confirmation_evidence"] == "Thank you for applying"
    assert (first["company"], first["title"]) == ("Éxample", "Robotics, engineer")
    assert (first["last_event_type"], first["last_event_at"][:10]) == ("interview", "2027-01-03")
    assert (second["method"], second["company"], second["applied_at"]) == ("manual", "", "")


def test_another_format_is_refused(test_app):
    assert test_app.get("/api/applications/export?format=json").status_code == 422
