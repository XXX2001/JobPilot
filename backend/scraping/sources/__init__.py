"""Deterministic source adapters. Importing the package fills ``ADAPTERS``."""

from backend.scraping.sources import (  # noqa: F401  (each registers itself)
    ats,
    indeed,
    linkedin_guest,
)
from backend.scraping.sources.base import ADAPTERS, Config, PollFn, PollResult, SourceError

__all__ = ["ADAPTERS", "Config", "PollFn", "PollResult", "SourceError"]
