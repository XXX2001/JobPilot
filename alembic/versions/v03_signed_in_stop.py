"""Request budget: a durable site-level stop that a successful request cannot clear.

Revision ID: v03_signed_in_stop
Revises: v02_verify_forms
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "v03_signed_in_stop"
down_revision: Union[str, Sequence[str], None] = "v02_verify_forms"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # SQLite keeps each statement at once: an interrupted upgrade must be able to run again.
    # Nullable, no default: a row without a stop has none, exactly as before.
    columns = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("host_budgets")}
    if "stopped_until" not in columns:
        op.execute("ALTER TABLE host_budgets ADD COLUMN stopped_until DATETIME")


def downgrade() -> None:
    op.execute("ALTER TABLE host_budgets DROP COLUMN stopped_until")
