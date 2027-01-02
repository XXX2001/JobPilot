"""Form receipt comparison and retry order. Older attempts have no baseline."""

import sqlalchemy as sa

from alembic import op

revision = "x03_form_outcomes"
down_revision = "x02_city_without_brackets"
branch_labels = None
depends_on = None

_COLUMNS = (
    ("receipt_baseline", sa.JSON), ("form_complete", sa.Boolean),
    ("driver_revision", sa.Integer), ("retry_priority", sa.Integer),
)


def upgrade() -> None:
    columns = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("prepare_requests")}
    for name, kind in _COLUMNS:
        if name not in columns:
            op.add_column("prepare_requests", sa.Column(name, kind, nullable=True))


def downgrade() -> None:
    for name, _ in reversed(_COLUMNS):
        op.drop_column("prepare_requests", name)
