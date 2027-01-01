"""How the last searches of each source ended. In memory only: it starts empty with the app."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel

Outcome = Literal["ok", "empty", "error"]

_HISTORY = 5
_DOWN_AFTER = 3  # runs in a row that were not ok; before that the source is "degraded"


class SourceHealth(BaseModel):
    """One source, as the sidebar of the queue shows it."""

    source: str
    status: Literal["healthy", "degraded", "down"] = "healthy"
    last_outcome: Outcome = "ok"
    last_attempt_at: datetime | None = None
    last_success_at: datetime | None = None
    consecutive_failures: int = 0
    last_error: str | None = None  # also kept after a later "empty": it often says why
    last_job_count: int = 0
    total_attempts: int = 0
    total_jobs: int = 0
    history: list[Outcome] = []


class SourceHealthTracker:
    def __init__(self) -> None:
        self._records: dict[str, SourceHealth] = {}

    def record(
        self, source: str, *, outcome: Outcome, job_count: int = 0, error: str = ""
    ) -> None:
        row = self._records.setdefault(source, SourceHealth(source=source))
        row.last_outcome, row.last_attempt_at = outcome, datetime.now(timezone.utc)
        row.last_job_count = job_count
        row.total_attempts += 1
        row.total_jobs += job_count
        row.history.append(outcome)
        del row.history[:-_HISTORY]
        if outcome == "ok":
            row.status, row.consecutive_failures, row.last_error = "healthy", 0, None
            row.last_success_at = row.last_attempt_at
            return
        row.consecutive_failures += 1
        row.status = "down" if row.consecutive_failures >= _DOWN_AFTER else "degraded"
        if outcome == "error":
            row.last_error = error[:500] or None

    def snapshot(self) -> list[SourceHealth]:
        return [self._records[name] for name in sorted(self._records)]
