"""What the owner searches for: the one reader of the ``search_settings`` row."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import cast

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.defaults import DAILY_LIMIT
from backend.matching.filters import JobFilters
from backend.models.user import SearchSettings


@dataclass(frozen=True)
class SearchPrefs:
    """The owner's search, in types. The defaults are those of an app without a saved search."""

    filters: JobFilters = field(default_factory=JobFilters)
    criteria: dict[str, object] = field(default_factory=dict[str, object])
    max_age_days: int | None = None
    max_results: int = 20  # per custom site
    daily_limit: int = DAILY_LIMIT
    sensitivity: str = "balanced"
    tailoring: bool = True

    @property
    def keywords(self) -> list[str]:
        """The search words, each once."""
        return _distinct(self.filters.keywords)

    @property
    def places(self) -> list[str]:
        """The places to search; one empty place when none is given."""
        return _distinct(self.filters.locations) or [""]


def _distinct(values: list[str]) -> list[str]:
    return list(dict.fromkeys(filter(None, (" ".join(str(v).split()) for v in values))))


def json_list(value: object, key: str) -> list[str]:
    """A list column holds a list, or ``{key: [...]}`` as the settings screen saves it."""
    if isinstance(value, dict):
        value = cast(dict[str, object], value).get(key)
    return list(cast(list[str], value)) if isinstance(value, list) else []


def prefs_of(row: SearchSettings | None) -> SearchPrefs:
    if row is None:
        return SearchPrefs()
    return SearchPrefs(
        filters=JobFilters(
            keywords=json_list(row.keywords, "include"),
            locations=json_list(row.locations, "items"),
            remote_only=bool(row.remote_only),
            excluded_keywords=json_list(row.excluded_keywords, "items"),
            excluded_companies=json_list(row.excluded_companies, "items"),
            min_score=float(row.min_match_score),
        ),
        criteria=row.criteria or {},
        max_age_days=row.max_job_age_days,
        max_results=row.max_results_per_source,
        daily_limit=row.daily_limit or DAILY_LIMIT,
        sensitivity=row.cv_modification_sensitivity,
        tailoring=row.cv_tailoring_enabled,
    )


async def load_prefs(db: AsyncSession) -> SearchPrefs:
    return prefs_of((await db.scalars(select(SearchSettings).limit(1))).first())
