"""/api/applications, /api/documents, /api/analytics and the setup status, over the real app."""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import update

from backend.applier import APPLICATION_STATUSES
from backend.database import AsyncSessionLocal
from backend.models.application import Application
from backend.models.job import JobMatch
from backend.utils.time import naive_utc_now
from tests.factories import make_job, make_job_match

UNSENT = {"pending", "cancelled", "failed", "awaiting_submission", "needs_verification"}


def test_an_application_from_its_first_state_to_the_answer(test_app):
    made = test_app.post("/api/applications", json={"method": "manual", "status": "pending"})
    assert made.status_code == 201 and made.json()["events"] == []
    url = f"/api/applications/{made.json()['id']}"
    for status in ("applied", "cancelled", "failed", "rejected", "offer", "interview"):
        assert test_app.patch(url, json={"status": status}).json()["status"] == status
    assert test_app.patch(url, json={"status": "not-a-status"}).status_code == 422
    event = {"event_type": "follow_up", "details": "Sent a polite nudge"}
    assert test_app.post(f"{url}/events", json=event).status_code == 201
    for kind in ("heard_back", "note"):  # The board sends these; both were refused.
        assert test_app.post(f"{url}/events", json={"event_type": kind}).status_code == 201
    assert test_app.post(f"{url}/events", json={"event_type": "other"}).status_code == 422
    shown = test_app.get(url).json()
    assert shown["status"] == "interview" and "follow_up" in str(shown["events"])
    for wanted, number in (("interview", 1), ("offer", 0)):
        listed = test_app.get(f"/api/applications?status={wanted}").json()
        assert len(listed["applications"]) == listed["total"] == number


async def test_marking_an_application_applied_marks_its_match(test_app):
    async with AsyncSessionLocal() as db:
        job = make_job(unique=True)
        db.add(job)
        await db.flush()
        match = make_job_match(job_id=job.id)
        db.add(match)
        await db.commit()
    made = test_app.post("/api/applications", json={"job_match_id": match.id, "status": "pending"})
    url = f"/api/applications/{made.json()['id']}"
    assert test_app.patch(url, json={"status": "applied"}).status_code == 200
    async with AsyncSessionLocal() as db:
        assert (await db.get(JobMatch, match.id)).status == "applied"


@pytest.mark.parametrize("method, path", [
    ("get", "/api/applications/999999"),
    ("get", "/api/documents/999999/cv/pdf"),
    ("get", "/api/documents/999999/letter/pdf"),
    ("get", "/api/documents/999999/diff"),
    ("post", "/api/documents/999999/regenerate"),
])
def test_what_is_not_there_is_404(test_app, method, path):
    body = {"json": {}} if method == "post" else {}
    assert getattr(test_app, method)(path, **body).status_code == 404


async def test_analytics_count_only_what_was_sent(test_app):
    async def numbers(days: int = 7) -> tuple[float, ...]:
        summary = test_app.get("/api/analytics/summary").json()
        trends = test_app.get(f"/api/analytics/trends?days={days}").json()["trends"]
        assert len(trends) == days
        return (summary["total_apps"], summary["apps_this_week"], summary["response_rate"],
                sum(day["count"] for day in trends))

    async with AsyncSessionLocal() as db:
        db.add_all([Application(method="manual", status=status) for status in UNSENT])
        await db.commit()
        assert await numbers() == (0, 0, 0.0, 0)
        db.add_all([Application(method="manual", status=status)
                    for status in APPLICATION_STATUSES - UNSENT])
        await db.commit()
        assert await numbers() == (4, 4, 75.0, 4)  # applied, interview, offer, rejected
        await db.execute(update(Application).where(Application.status == "applied")
                         .values(created_at=naive_utc_now() - timedelta(days=10)))
        await db.commit()
        assert await numbers() == (4, 3, 75.0, 3)
        assert (await numbers(30))[3] == 4


def test_the_setup_page_is_told_what_is_missing(test_app):
    shown = test_app.get("/api/settings/status").json()
    assert {"llm_key_set", "tectonic_found", "base_cv_uploaded", "setup_complete"} <= shown.keys()


def test_a_site_of_the_owner_is_added_once(test_app):
    url, body = "/api/settings/custom-sites", {"name": "acme.test", "url": "https://acme.fr/"}
    first = test_app.post(url, json=body)
    assert first.status_code == 200
    again = test_app.post(url, json=body)
    assert again.status_code == 409 and "in the list already" in again.json()["detail"]
    assert test_app.delete(f"{url}/{first.json()['id']}").status_code == 200
