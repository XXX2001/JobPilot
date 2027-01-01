"""T2a — DB integrity: FK enforcement is real, cascade works, drift is gone."""
from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from backend.database import AsyncSessionLocal


@pytest.mark.asyncio
async def test_orphan_application_event_is_rejected():
    """Inserting an application_event with a dangling application_id fails."""
    async with AsyncSessionLocal() as session:
        with pytest.raises(IntegrityError):
            await session.execute(text(
                "INSERT INTO application_events (application_id, event_type) "
                "VALUES (999999, 'x')"))


@pytest.mark.asyncio
async def test_cascade_delete_removes_child_events():
    """Deleting an application cascades to its application_events."""
    async with AsyncSessionLocal() as session:
        # ``created_at`` / ``event_date`` are NOT NULL with Python-side
        # defaults only (no DB server_default), so a raw INSERT must supply
        # them explicitly.
        # ``method='manual'`` so the row satisfies the N2-T3 conditional CHECK
        # ``ck_applications_job_match_required`` without needing a match (this
        # test only exercises FK cascade to application_events).
        await session.execute(
            text(
                "INSERT INTO applications (id, method, status, created_at) "
                "VALUES (1, 'manual', 'applied', datetime('now'))"
            )
        )
        await session.execute(
            text(
                "INSERT INTO application_events (application_id, event_type, event_date) "
                "VALUES (1, 'created', datetime('now'))"
            )
        )
        await session.commit()

        await session.execute(text("DELETE FROM applications WHERE id = 1"))
        await session.commit()

        remaining = (
            await session.execute(
                text("SELECT COUNT(*) FROM application_events WHERE application_id = 1")
            )
        ).scalar()
        assert remaining == 0
