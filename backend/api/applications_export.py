"""GET /api/applications/export: every application as one CSV file."""

from __future__ import annotations

import csv
import io
from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, Response
from sqlalchemy import select

from backend.api.deps import DBSession
from backend.models.application import Application, ApplicationEvent
from backend.models.job import Job, JobMatch

router = APIRouter(prefix="/api/applications", tags=["applications"], redirect_slashes=False)

# Each column and where it is read, in the order of the file.
_COLUMNS = (
    Application.applied_at, Application.status, Application.method,
    Application.confirmation_source, Application.confirmation_evidence,
    Job.company, Job.title, Job.location, Job.salary_text, Job.url.label("job_url"),
    JobMatch.score, JobMatch.ats_score,
    ApplicationEvent.event_type.label("last_event_type"),
    ApplicationEvent.event_date.label("last_event_at"),
    ApplicationEvent.details.label("last_event_details"),
)


@router.get("/export", response_class=Response)
async def export_applications(db: DBSession, format: Literal["csv"]) -> Response:
    newest_event = (
        select(ApplicationEvent.id)
        .where(ApplicationEvent.application_id == Application.id)
        .order_by(ApplicationEvent.event_date.desc(), ApplicationEvent.id.desc())
        .limit(1).correlate(Application).scalar_subquery()
    )
    rows = await db.execute(
        select(*_COLUMNS).select_from(Application)
        .outerjoin(JobMatch, Application.job_match_id == JobMatch.id)
        .outerjoin(Job, JobMatch.job_id == Job.id)
        .outerjoin(ApplicationEvent, ApplicationEvent.id == newest_event)
        .order_by(Application.created_at)
    )
    file = io.StringIO()
    writer = csv.writer(file)
    writer.writerow(rows.keys())
    for row in rows:
        # Stored times are naive UTC: a spreadsheet is told so. An empty cell is a null.
        writer.writerow([value.replace(tzinfo=UTC).isoformat() if isinstance(value, datetime)
                         else value for value in row])
    return Response(
        file.getvalue(), media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition":
                 f'attachment; filename="jobpilot-applications-{datetime.now(UTC):%Y%m%d}.csv"'},
    )
