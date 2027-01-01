"""Did the site search the country that it was asked for? By the words of the cards themselves.

A site that does not know a place searches somewhere else without a word: for "France" LinkedIn
once answered with jobs in India. So no card gets the country of its search before the page has
shown that the site understood it.
"""

from __future__ import annotations

from dataclasses import dataclass

from backend.matching.scorer import job_countries
from backend.models.schemas import RawJob

MIN_ELSEWHERE = 3  # one or two jobs abroad also stand in a right answer
MAX_INSIDE = 0.2  # a search near a border also brings jobs from beyond it


def country_of(place: str) -> str:
    """The 2-letter code of the one country that a place names, or ""."""
    found = job_countries(place, "")
    return next(iter(found)) if len(found) == 1 else ""


@dataclass(frozen=True)
class PlaceCheck:
    inside: int  # cards that name the country that was asked for
    outside: int  # cards that name only other ones

    @property
    def elsewhere(self) -> bool:
        return self.outside >= MIN_ELSEWHERE and (
            self.inside <= MAX_INSIDE * (self.inside + self.outside))


def check(jobs: list[RawJob], country: str) -> PlaceCheck:
    if not country:
        return PlaceCheck(0, 0)
    named = [found for job in jobs if (found := job_countries(job.location, job.country))]
    inside = sum(country in found for found in named)
    return PlaceCheck(inside, len(named) - inside)


def stamp(jobs: list[RawJob], country: str) -> bool:
    """Give the jobs the country of their search where the page proved it. Returns False, and
    changes nothing, when the site searched somewhere else."""
    result = check(jobs, country)
    if result.elsewhere:
        return False
    for job in jobs if result.inside else ():
        named = job_countries(job.location, job.country)
        if not job.country and (not named or country in named):
            job.country = country
    return True
