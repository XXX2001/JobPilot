"""Data schemas shared between scraping, matching and writing."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field


class RawJob(BaseModel):
    """Raw job data from any source before DB storage."""

    external_id: str = ""
    title: str = Field(max_length=300)
    company: str = Field(max_length=200)
    location: str = Field(default="", max_length=200)
    salary_text: str = Field(default="", max_length=100)
    salary_min: int | None = None
    salary_max: int | None = None
    description: str = Field(default="", max_length=20000)
    requirements: list[str] = Field(default_factory=list)
    benefits: list[str] = Field(default_factory=list)
    url: str = Field(default="", max_length=2048)
    apply_url: str = Field(default="", max_length=2048)
    apply_method: str = ""
    posted_at: datetime | None = None
    source_name: str = ""
    country: str = ""
    raw_data: dict[str, Any] | None = None


class JobDetails(BaseModel):
    """Enriched job for matching and pipeline."""

    id: int | None = None
    title: str
    company: str
    location: str = ""
    description: str = ""
    salary_min: int | None = None
    salary_max: int | None = None
    posted_at: datetime | None = None
    posted_date: datetime | None = None  # alias for recency scoring
    url: str = ""
    score: float | None = None
    apply_url: str = ""
    apply_method: str = ""
    country: str = ""
