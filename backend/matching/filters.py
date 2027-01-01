"""The search filters that a job must pass."""

from __future__ import annotations

from dataclasses import dataclass, field

from backend.defaults import MIN_MATCH_SCORE


@dataclass
class JobFilters:
    keywords: list[str] = field(default_factory=list[str])
    excluded_keywords: list[str] = field(default_factory=list[str])
    locations: list[str] = field(default_factory=list[str])
    experience_range: tuple[int, int] | None = None
    remote_only: bool = False
    languages: list[str] = field(default_factory=list[str])
    excluded_companies: list[str] = field(default_factory=list[str])
    min_score: float = MIN_MATCH_SCORE
