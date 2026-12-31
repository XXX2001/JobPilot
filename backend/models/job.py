"""Tables for job sources, jobs and matches."""

from __future__ import annotations

from datetime import date, datetime
from typing import Optional

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    false,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from backend.models.base import Base
from backend.utils.time import naive_utc_now


class JobSource(Base):
    __tablename__ = "job_sources"
    # ``name`` is a natural key (the source identifier shown in the UI and used
    # by the batch runner). The explicit ``UniqueConstraint`` keeps the name
    # deterministic so the model and the ``t2b2_unique_keys`` migration produce
    # the identical schema object (``compare_metadata`` is the judge). It also
    # supersedes the old non-unique ``ix_job_sources_name`` index — a unique
    # constraint provides its own index for lookups.
    __table_args__ = (
        UniqueConstraint("name", name="uq_job_sources_name"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String, nullable=False)
    type: Mapped[str] = mapped_column(String, nullable=False, index=True)
    url: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    config: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    prompt_template: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    last_scraped_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=naive_utc_now)
    # Monitor poll state (m01). NULL interval/window = the adapter's default.
    poll_interval_s: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    next_poll_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True, index=True)
    etag: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    fail_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    last_error: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    window_hours: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    # When the seeding poll succeeded (m02). Older postings are stored, not notified.
    first_polled_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)


_HAS_EXTERNAL_ID = "external_id IS NOT NULL AND external_id != ''"


class Job(Base):
    __tablename__ = "jobs"
    # Job identity is (source, external_id) when the source gives a stable ID;
    # ``dedup_hash`` stays the cross-source fallback (spec D2).
    __table_args__ = (
        Index(
            "uq_jobs_source_external",
            "source_id",
            "external_id",
            unique=True,
            sqlite_where=text(_HAS_EXTERNAL_ID),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    source_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("job_sources.id", ondelete="SET NULL"),
        nullable=True, index=True,
    )
    external_id: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    title: Mapped[str] = mapped_column(String, nullable=False)
    company: Mapped[str] = mapped_column(String, nullable=False)
    location: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    country: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    salary_text: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    salary_min: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    salary_max: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    requirements: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    benefits: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    url: Mapped[str] = mapped_column(String, nullable=False)
    apply_url: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    apply_method: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    posted_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    scraped_at: Mapped[datetime] = mapped_column(DateTime, default=naive_utc_now, index=True)
    dedup_hash: Mapped[str] = mapped_column(String, nullable=False, unique=True)
    raw_data: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    first_seen_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    last_seen_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)


class JobMatch(Base):
    __tablename__ = "job_matches"
    __table_args__ = (
        Index("ix_job_matches_job_id_matched_at", "job_id", "matched_at"),
        # One match per (job, batch_date): the morning batch must not store the
        # same job twice in a single day. Replaces the old non-unique
        # ``ix_job_matches_job_id_batch_date`` index (a unique constraint
        # provides its own index). ``batch_date`` is nullable and SQLite treats
        # multiple NULLs as DISTINCT, so the constraint only bites for non-NULL
        # batch dates — intended (ad-hoc, dateless matches stay unconstrained).
        UniqueConstraint(
            "job_id", "batch_date", name="uq_job_matches_job_id_batch_date"
        ),
        CheckConstraint(
            "status IN ('new', 'skipped', 'applying', 'applied', "
            "'rejected', 'selected')",
            name="ck_job_matches_status",
        ),
        CheckConstraint(
            "triage IS NULL OR triage IN ('apply', 'maybe', 'skip', 'title_only', 'closed')",
            name="ck_job_matches_triage",
        ),
        CheckConstraint(
            "owner_label IS NULL OR owner_label IN ('want', 'reject')",
            name="ck_job_matches_owner_label",
        ),
        # Queue listing filters by ``status`` and orders by ``batch_date`` /
        # ``score`` (``backend/api/queue.py``); this covering index serves that
        # hot path without scanning the table.
        Index(
            "ix_job_matches_status_batch_date_score",
            "status",
            "batch_date",
            "score",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    job_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("jobs.id", ondelete="CASCADE"), nullable=False,
    )
    score: Mapped[float] = mapped_column(Float, nullable=False)
    keyword_hits: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    # What ``score`` was computed from: "{cv_hash12}:{GAZETTEER_VERSION}". NULL on rows
    # scored before the gazetteer scorer; ``rescore_all`` recomputes a stale match.
    score_basis: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    # What ``score`` rests on (``ScoreResult``): a title-only score, and a location a
    # country filter let through without proof. The queue lists provisional matches last.
    provisional: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    location_unverified: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    status: Mapped[str] = mapped_column(String, default="new", nullable=False, index=True)
    batch_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    matched_at: Mapped[datetime] = mapped_column(DateTime, default=naive_utc_now)
    gap_severity: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    ats_score: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    fit_assessment_json: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    triage: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    triage_reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    triage_quote: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    triage_missing: Mapped[Optional[list]] = mapped_column(JSON(none_as_null=True), nullable=True)
    triage_model: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    triaged_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    criteria_hash: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    owner_label: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    # Title-only rank of a match whose posting has no text yet (``backend/matching/prescore.py``):
    # it orders the queue and says whose description is read first.
    pre_score: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    # Attempts to read the description from the posting's page, and the last one.
    enrich_tries: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    enriched_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)


class HostBudget(Base):
    """What one job site was asked and when it may be asked again.

    ``host`` is the site for signed-out requests, and the site followed by ``#signed-in``
    for posting pages read in the signed-in JobPilot Chrome.
    """

    __tablename__ = "host_budgets"

    host: Mapped[str] = mapped_column(String, primary_key=True)
    # Changes with every grant: two writers that read the same row cannot both take it.
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    last_request_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    next_allowed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    day: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    day_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    day_enriched: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    blocked_until: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    # A durable site-level stop recorded after an objection (``backend/scraping/budget.py``).
    # Unlike ``blocked_until`` (the adaptive back-off an accepted request forgives), an ordinary
    # successful settlement never clears it: only an explicit resume or its own expiry lifts it.
    stopped_until: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    block_seconds: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    block_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    # The kind of request ("search" or "enrich") that was refused last, while refusals count.
    block_kind: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    last_kind: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    last_note: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    # The gap between two requests is multiplied by this: a refusal doubles it, an accepted
    # request brings it back towards 1 by a small step (``backend/scraping/budget.py``).
    gap_factor: Mapped[float] = mapped_column(
        Float, nullable=False, default=1.0, server_default="1"
    )
    # The same wait on the clock that cannot be set: seconds since this boot, and the boot.
    boot_id: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    mono_at: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    mono_wait: Mapped[Optional[float]] = mapped_column(Float, nullable=True)


class SearchPlanItem(Base):
    """One search of a job board: a keyword in a place, one page. ``pending`` = it waits."""

    __tablename__ = "search_plan"
    __table_args__ = (
        UniqueConstraint("source_id", "keyword", "location", "page", name="uq_search_plan_item"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    source_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("job_sources.id", ondelete="CASCADE"), nullable=False,
    )
    keyword: Mapped[str] = mapped_column(String, nullable=False)
    location: Mapped[str] = mapped_column(String, nullable=False)
    page: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    pending: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false(), index=True
    )
    requested_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    last_fetched_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    last_found: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    last_new: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    fail_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    last_error: Mapped[Optional[str]] = mapped_column(String, nullable=True)
