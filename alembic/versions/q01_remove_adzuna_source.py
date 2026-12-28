"""Remove the Adzuna job source. Jobs that pointed to it stay, without a source.

Revision ID: q01_remove_adzuna_source
Revises: p01_autopilot_site_profile
"""

from typing import Sequence, Union

from alembic import op

revision: str = "q01_remove_adzuna_source"
down_revision: Union[str, Sequence[str], None] = "p01_autopilot_site_profile"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_ADZUNA = "name = 'adzuna' AND type = 'api'"


def upgrade() -> None:
    # Foreign keys are not enforced during a migration, so ON DELETE SET NULL is done by hand.
    op.execute(
        "UPDATE jobs SET source_id = NULL "
        f"WHERE source_id IN (SELECT id FROM job_sources WHERE {_ADZUNA})")
    op.execute(f"DELETE FROM job_sources WHERE {_ADZUNA}")


def downgrade() -> None:
    pass  # nothing to bring back: the code that used the row is gone
