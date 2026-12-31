"""Automation level: what happens while sending is off.

Revision ID: x01_automation_stage
Revises: v03_signed_in_stop
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "x01_automation_stage"
down_revision: Union[str, Sequence[str], None] = "v03_signed_in_stop"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_COLUMNS = (("stage", "VARCHAR"), ("stage_since", "DATETIME"))


def upgrade() -> None:
    columns = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("autopilot_settings")}
    # SQLite keeps each statement at once: an interrupted upgrade must be able to run again.
    for name, kind in _COLUMNS:
        if name not in columns:
            op.execute(f"ALTER TABLE autopilot_settings ADD COLUMN {name} {kind}")


def downgrade() -> None:
    for name, _kind in _COLUMNS:
        op.execute(f"ALTER TABLE autopilot_settings DROP COLUMN {name}")
