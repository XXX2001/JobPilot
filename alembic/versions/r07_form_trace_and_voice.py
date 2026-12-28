"""Forms: where a run's trace is, which CV went along, and how written texts refer to the owner.

Revision ID: r07_form_trace_and_voice
Revises: q01_remove_adzuna_source
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "r07_form_trace_and_voice"
down_revision: Union[str, Sequence[str], None] = "q01_remove_adzuna_source"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# Every column is nullable and has no default: an empty value means the behaviour of before.
_COLUMNS = (
    ("prepare_requests", "attempt_id", "VARCHAR"),
    ("prepare_requests", "cv_note", "TEXT"),
    ("user_profile", "text_voice", "VARCHAR"),
    ("user_profile", "write_below_b2", "BOOLEAN"),
)


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    for table, column, kind in _COLUMNS:
        # SQLite keeps each statement at once: an interrupted upgrade must be able to run again.
        if column not in {c["name"] for c in inspector.get_columns(table)}:
            op.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")


def downgrade() -> None:
    for table, column, _ in reversed(_COLUMNS):
        op.execute(f"ALTER TABLE {table} DROP COLUMN {column}")
