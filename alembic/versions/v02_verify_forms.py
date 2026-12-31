"""Autopilot: the Full level verifies each form before a send.

Revision ID: v02_verify_forms
Revises: v01_automation_levels
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "v02_verify_forms"
down_revision: Union[str, Sequence[str], None] = "v01_automation_levels"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_COLUMNS = ("verify_forms",)


def upgrade() -> None:
    columns = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("autopilot_settings")}
    # SQLite keeps each statement at once: an interrupted upgrade must be able to run again.
    for name in _COLUMNS:
        if name not in columns:
            op.execute(
                f"ALTER TABLE autopilot_settings ADD COLUMN {name} BOOLEAN NOT NULL DEFAULT 0")


def downgrade() -> None:
    for name in _COLUMNS:
        op.execute(f"ALTER TABLE autopilot_settings DROP COLUMN {name}")
