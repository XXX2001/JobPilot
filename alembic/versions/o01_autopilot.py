"""Autopilot: the owner's confirmation, picked jobs and accepted notices.

Revision ID: o01_autopilot
Revises: n01_form_model_shortlist
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "o01_autopilot"
down_revision: Union[str, Sequence[str], None] = "n01_form_model_shortlist"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _columns(table: str) -> set[str]:
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns(table)}


def upgrade() -> None:
    # SQLite keeps each statement at once: an interrupted upgrade must be able to run again.
    if "accepted_terms" not in _columns("applications"):
        op.execute("ALTER TABLE applications ADD COLUMN accepted_terms JSON")
    if "auto_picked" not in _columns("prepare_requests"):
        op.execute(
            "ALTER TABLE prepare_requests ADD COLUMN auto_picked BOOLEAN NOT NULL DEFAULT 0"
        )
    if not sa.inspect(op.get_bind()).has_table("autopilot_settings"):
        op.create_table(
            "autopilot_settings",
            sa.Column("id", sa.Integer(), primary_key=True, server_default="1"),
            *(
                sa.Column(name, sa.Boolean(), nullable=False, server_default=sa.false())
                for name in ("enabled", "paused", "accept_terms", "auto_pick", "send_written")
            ),
            sa.Column("confirmed_at", sa.DateTime(), nullable=True),
            sa.Column("active_from", sa.String(), nullable=False, server_default="08:30"),
            sa.Column("active_until", sa.String(), nullable=False, server_default="20:30"),
            sa.CheckConstraint("id = 1", name="ck_autopilot_settings_single_row"),
        )


def downgrade() -> None:
    op.drop_table("autopilot_settings")
    op.execute("ALTER TABLE prepare_requests DROP COLUMN auto_picked")
    op.execute("ALTER TABLE applications DROP COLUMN accepted_terms")
