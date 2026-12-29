"""Request budget: the gap between two requests to a site widens after a refusal.

Revision ID: r08_adaptive_gap
Revises: r07_form_trace_and_voice
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "r08_adaptive_gap"
down_revision: Union[str, Sequence[str], None] = "r07_form_trace_and_voice"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # SQLite keeps each statement at once: an interrupted upgrade must be able to run again.
    # A stored budget row starts at 1, which is the pace of before.
    columns = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("host_budgets")}
    if "gap_factor" not in columns:
        op.execute("ALTER TABLE host_budgets ADD COLUMN gap_factor FLOAT NOT NULL DEFAULT 1")


def downgrade() -> None:
    op.execute("ALTER TABLE host_budgets DROP COLUMN gap_factor")
