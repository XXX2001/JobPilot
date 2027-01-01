"""Deterministic source adapters, by the name in ``JobSource.config["adapter"]``."""

from functools import partial

from backend.scraping.sources import ats, indeed, linkedin_guest
from backend.scraping.sources.base import Config, PollFn, PollResult, SourceError

ADAPTERS: dict[str, PollFn] = {
    **{name: partial(ats.poll, name) for name in ats.ATS_BOARDS},
    "indeed": indeed.poll,
    "linkedin_guest": linkedin_guest.poll,
}

__all__ = ["ADAPTERS", "Config", "PollFn", "PollResult", "SourceError"]
