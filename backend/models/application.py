"""Tables for applications and their events."""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import (
    JSON,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column

from backend.models.base import Base
from backend.utils.time import naive_utc_now


class Application(Base):
    __tablename__ = "applications"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'applied', 'cancelled', 'failed', "
            "'awaiting_submission', 'needs_verification', "
            "'interview', 'offer', 'rejected')",
            name="ck_applications_status",
        ),
        CheckConstraint(
            "confirmation_source IS NULL OR confirmation_source IN "
            "('destination', 'user', 'legacy_unknown')",
            name="ck_applications_confirmation_source",
        ),
        CheckConstraint(
            "method IN ('auto', 'assisted', 'manual')",
            name="ck_applications_method",
        ),
        # A non-manual application is always created from a concrete match
        # (the auto/assisted apply pipelines). Only the manual-apply path
        # legitimately records an application without a ``job_match_id``.
        CheckConstraint(
            "method = 'manual' OR job_match_id IS NOT NULL",
            name="ck_applications_job_match_required",
        ),
        # Tracker listing filters by ``status`` and orders by ``created_at``
        # (``backend/api/applications.py``); this covering index serves it.
        Index("ix_applications_status_created", "status", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    job_match_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("job_matches.id", ondelete="SET NULL"),
        nullable=True, index=True,
    )
    method: Mapped[str] = mapped_column(String, nullable=False)
    status: Mapped[str] = mapped_column(String, default="pending", index=True)
    applied_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True, index=True)
    # W11: when this row reserved an automated-submission slot (naive UTC).
    # Cleared when non-submission is established; the daily guard counts it.
    quota_reserved_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True, index=True)
    notes: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    # W06: how an applied row's submission is known — destination page
    # evidence, explicit user attestation, or legacy (pre-W06, unproven).
    confirmation_source: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    confirmation_evidence: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # The words of each notice or condition that autopilot accepted for the owner.
    accepted_terms: Mapped[Optional[list]] = mapped_column(
        JSON(none_as_null=True), nullable=True
    )
    error_log: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=naive_utc_now, index=True)
    last_correspondence_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime, nullable=True
    )


class ApplicationEvent(Base):
    __tablename__ = "application_events"
    __table_args__ = (
        Index(
            "ix_application_events_application_id_event_date",
            "application_id",
            "event_date",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    application_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("applications.id", ondelete="CASCADE"), nullable=False,
    )
    event_type: Mapped[str] = mapped_column(String, nullable=False)
    details: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    event_date: Mapped[datetime] = mapped_column(DateTime, default=naive_utc_now)
