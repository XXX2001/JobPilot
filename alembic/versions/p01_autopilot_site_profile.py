"""Autopilot: the owner's permission to send with the profile of a job site.

Revision ID: p01_autopilot_site_profile
Revises: o01_autopilot
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "p01_autopilot_site_profile"
down_revision: Union[str, Sequence[str], None] = "o01_autopilot"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    columns = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("autopilot_settings")}
    # SQLite keeps each statement at once: an interrupted upgrade must be able to run again.
    if "site_profile" not in columns:
        op.execute(
            "ALTER TABLE autopilot_settings ADD COLUMN site_profile BOOLEAN NOT NULL DEFAULT 0")


def downgrade() -> None:
    op.execute("ALTER TABLE autopilot_settings DROP COLUMN site_profile")
