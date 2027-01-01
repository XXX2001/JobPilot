"""The identity of a job: a work mode in brackets after the city is no part of it.

One source writes "Paris (On-site)", another "Paris, France": the same job had two keys, and its
text was judged again each time that the other source showed it. ``jobs.dedup_hash`` is written
anew for the places with brackets. A row whose new key another row holds keeps its old one: the
two are stored as two jobs already, and stay so.

Revision ID: x02_city_without_brackets
Revises: x01_automation_stage
"""

import hashlib
import re
from collections.abc import Callable
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "x02_city_without_brackets"
down_revision: Union[str, Sequence[str], None] = "x01_automation_stage"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_NOT_THE_CITY = re.compile(
    r"\((?:\d[\dAB]{1,4}|on-?site|sur site|sur place|pr[ée]sentiel|hybride?|remote|"
    r"[àa] distance|t[ée]l[ée]travail|vor ort)\)\s*$", re.IGNORECASE)


def _norm(text: str | None) -> str:
    return re.sub(r"\s+", " ", (text or "").lower()).strip()


def _with(location: str | None) -> str:
    return (location or "").split(",")[0]


def _without(location: str | None) -> str:
    """Frozen copy of ``backend.scraping.deduplicator.dedup_key`` as of this revision."""
    return _NOT_THE_CITY.sub("", _with(location).strip())


def _rehash(city: Callable[[str | None], str]) -> None:
    connection = op.get_bind()
    rows = connection.execute(sa.text(
        "SELECT id, company, title, location FROM jobs WHERE location LIKE '%(%' ORDER BY id"))
    for job_id, company, title, location in rows.fetchall():
        key = f"{_norm(company)}|{_norm(title)}|{_norm(city(location))}"
        connection.execute(
            sa.text("UPDATE OR IGNORE jobs SET dedup_hash = :key WHERE id = :id"),
            {"key": hashlib.md5(key.encode()).hexdigest(), "id": job_id})


def upgrade() -> None:
    _rehash(_without)


def downgrade() -> None:
    _rehash(_with)
