"""Tables for the profile, search settings and site accounts."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, Boolean, CheckConstraint, DateTime, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from backend.models.base import Base
from backend.utils.time import naive_utc_now


class UserProfile(Base):
    __tablename__ = "user_profile"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    full_name: Mapped[str] = mapped_column(String, nullable=False)
    email: Mapped[str] = mapped_column(String, nullable=False)
    phone: Mapped[str | None] = mapped_column(String, nullable=True)
    location: Mapped[str | None] = mapped_column(String, nullable=True)
    linkedin_url: Mapped[str | None] = mapped_column(String, nullable=True)
    driver_license: Mapped[str | None] = mapped_column(String, nullable=True)
    mobility: Mapped[str | None] = mapped_column(String, nullable=True)
    base_cv_path: Mapped[str | None] = mapped_column(String, nullable=True)
    base_letter_path: Mapped[str | None] = mapped_column(String, nullable=True)
    additional_info: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    last_dashboard_seen_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    encrypted_job_site_password: Mapped[str | None] = mapped_column(String, nullable=True)
    # How written texts refer to the owner: "feminine", "masculine" or "neutral" (also when empty).
    text_voice: Mapped[str | None] = mapped_column(String, nullable=True)
    # Write in the language of the posting also when the owner's level in it is below B2.
    write_below_b2: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=naive_utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=naive_utc_now)


class SearchSettings(Base):
    __tablename__ = "search_settings"
    __table_args__ = (
        CheckConstraint(
            "cv_modification_sensitivity IN "
            "('conservative', 'balanced', 'aggressive')",
            name="ck_search_settings_cv_sensitivity",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    keywords: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    excluded_keywords: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    locations: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    salary_min: Mapped[int | None] = mapped_column(Integer, nullable=True)
    experience_min: Mapped[int | None] = mapped_column(Integer, nullable=True)
    experience_max: Mapped[int | None] = mapped_column(Integer, nullable=True)
    remote_only: Mapped[bool] = mapped_column(nullable=False, default=False)
    job_types: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    languages: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    excluded_companies: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    daily_limit: Mapped[int] = mapped_column(Integer, default=10)
    min_match_score: Mapped[float] = mapped_column(nullable=False, default=30.0)
    countries: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    cv_modification_sensitivity: Mapped[str] = mapped_column(
        String, default="balanced", nullable=False
    )
    cv_tailoring_enabled: Mapped[bool] = mapped_column(
        default=True, nullable=False, server_default="1"
    )
    max_results_per_source: Mapped[int] = mapped_column(
        Integer, default=20, nullable=False, server_default="20"
    )
    max_job_age_days: Mapped[int | None] = mapped_column(
        Integer, nullable=True, default=None
    )
    criteria: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True), nullable=True)


class SiteCredential(Base):
    __tablename__ = "site_credentials"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    site_name: Mapped[str] = mapped_column(String, nullable=False, unique=True)
    encrypted_email: Mapped[str | None] = mapped_column(String, nullable=True)
    encrypted_password: Mapped[str | None] = mapped_column(String, nullable=True)
    method: Mapped[str | None] = mapped_column(String, nullable=True)
    status: Mapped[str | None] = mapped_column(String, nullable=True)
    login_url: Mapped[str | None] = mapped_column(String, nullable=True)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    note: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=naive_utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=naive_utc_now)
