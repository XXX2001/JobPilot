"""Tables for answers, prepare requests, form model and autopilot settings."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    false,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from backend.models.base import Base
from backend.utils.time import naive_utc_now


class StoredAnswer(Base):
    __tablename__ = "stored_answers"
    __table_args__ = (
        CheckConstraint(
            "answer_class IN ('fact', 'changes', 'company', 'written')",
            name="ck_stored_answers_class",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    meaning: Mapped[str] = mapped_column(String, nullable=False)
    value: Mapped[str] = mapped_column(Text, nullable=False)
    answer_class: Mapped[str] = mapped_column(String, nullable=False)
    language: Mapped[str | None] = mapped_column(String, nullable=True)
    company: Mapped[str | None] = mapped_column(String, nullable=True)
    source: Mapped[str] = mapped_column(String, nullable=False)
    confirmed_at: Mapped[datetime] = mapped_column(
        DateTime, default=naive_utc_now, server_default=func.current_timestamp()
    )
    review_after: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class AnswerWording(Base):
    __tablename__ = "answer_wordings"
    __table_args__ = (
        UniqueConstraint(
            "answer_id",
            "question_norm",
            "options_hash",
            name="uq_answer_wordings_answer_question_options",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    answer_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("stored_answers.id", ondelete="CASCADE"), nullable=False
    )
    question_norm: Mapped[str] = mapped_column(Text, nullable=False)
    options_hash: Mapped[str] = mapped_column(String, nullable=False, default="", server_default="")
    chosen_option: Mapped[str | None] = mapped_column(Text, nullable=True)
    fact_value: Mapped[str] = mapped_column(Text, nullable=False)
    approved_at: Mapped[datetime] = mapped_column(
        DateTime, default=naive_utc_now, server_default=func.current_timestamp()
    )


class OpenQuestion(Base):
    __tablename__ = "open_questions"
    __table_args__ = (
        CheckConstraint("kind IN ('fact', 'consent', 'sensitive')", name="ck_open_questions_kind"),
        CheckConstraint(
            "status IN ('open', 'answered', 'dropped')", name="ck_open_questions_status"
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    job_match_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("job_matches.id", ondelete="CASCADE"), nullable=False, index=True
    )
    question: Mapped[str] = mapped_column(Text, nullable=False)
    options: Mapped[list[str]] = mapped_column(
        JSON, nullable=False, default=list, server_default="[]")
    kind: Mapped[str] = mapped_column(String, nullable=False)
    status: Mapped[str] = mapped_column(
        String, nullable=False, default="open", server_default="open"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=naive_utc_now, server_default=func.current_timestamp()
    )


class PrepareRequest(Base):
    __tablename__ = "prepare_requests"
    __table_args__ = (
        CheckConstraint(
            "status IN ('queued', 'filling', 'ready', 'needs_owner', 'failed', 'closed')",
            name="ck_prepare_requests_status",
        ),
        Index(
            "uq_prepare_requests_active_match",
            "job_match_id",
            unique=True,
            sqlite_where=text("status IN ('queued', 'filling', 'ready', 'needs_owner')"),
        ),
        Index("ix_prepare_requests_status_requested", "status", "requested_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    job_match_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("job_matches.id", ondelete="CASCADE"), nullable=False
    )
    application_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("applications.id", ondelete="SET NULL"), nullable=True
    )
    apply_url: Mapped[str] = mapped_column(String, nullable=False)
    host: Mapped[str] = mapped_column(String, nullable=False)
    status: Mapped[str] = mapped_column(
        String, nullable=False, default="queued", server_default="queued"
    )
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    model: Mapped[str | None] = mapped_column(String, nullable=True)
    steps: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    seconds: Mapped[float] = mapped_column(Float, nullable=False, default=0, server_default="0")
    new_answers: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, nullable=False, default=list, server_default="[]"
    )
    target_id: Mapped[str | None] = mapped_column(String, nullable=True)
    receipt_baseline: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True))
    form_complete: Mapped[bool | None] = mapped_column(Boolean)
    driver_revision: Mapped[int | None] = mapped_column(Integer)
    retry_priority: Mapped[int | None] = mapped_column(Integer)
    # The hosts the form went through: they tell which application system it used.
    reached_hosts: Mapped[list[str] | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    # The folder under data/attempts that holds what was attached and the trace of the steps.
    attempt_id: Mapped[str | None] = mapped_column(String, nullable=True)
    # Which CV went along: the adapted one, or the base CV and why.
    cv_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Queued by autopilot, not by the owner.
    auto_picked: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    requested_at: Mapped[datetime] = mapped_column(
        DateTime, default=naive_utc_now, server_default=func.current_timestamp()
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class FormModelSetting(Base):
    __tablename__ = "form_model_settings"
    __table_args__ = (
        CheckConstraint(
            "mode IN ('off', 'auto', 'local', 'claude')", name="ck_form_model_settings_mode"
        ),
        CheckConstraint("id = 1", name="ck_form_model_settings_single_row"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1, server_default="1")
    mode: Mapped[str] = mapped_column(String, nullable=False, default="off", server_default="off")
    url: Mapped[str] = mapped_column(String, nullable=False, default="", server_default="")
    model: Mapped[str] = mapped_column(String, nullable=False, default="", server_default="")
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    plain_http_ok: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )


class AutopilotSetting(Base):
    """The owner's confirmation that JobPilot may send without a review; one row."""

    __tablename__ = "autopilot_settings"
    __table_args__ = (CheckConstraint("id = 1", name="ck_autopilot_settings_single_row"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1, server_default="1")
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    # What happens while sending is off: "off", "find" or "prepare".
    stage: Mapped[str | None] = mapped_column(String, nullable=True)
    stage_since: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    paused: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    # Each option has its own confirmation.
    accept_terms: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    auto_pick: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    send_written: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    # On LinkedIn, Indeed and Welcome to the Jungle the site's own profile goes along.
    site_profile: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    # The Full level ticks a box that only declares having read and accepted a notice or terms.
    declare_notices: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    # The Full level verifies each form and holds any on which one step raised a concern.
    verify_forms: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # Local time, "HH:MM".
    active_from: Mapped[str] = mapped_column(
        String, nullable=False, default="08:30", server_default="08:30"
    )
    active_until: Mapped[str] = mapped_column(
        String, nullable=False, default="20:30", server_default="20:30"
    )
