"""Paced board search: a request budget per site, the search plan, and the title rank.

Revision ID: r01_paced_search
Revises: q01_remove_adzuna_source
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "r01_paced_search"
down_revision: Union[str, Sequence[str], None] = "q01_remove_adzuna_source"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# SQLite keeps each statement at once, while the revision is recorded at the end: an upgrade
# interrupted in between must be able to run again. Columns are added, no table is rebuilt,
# so the stored jobs and matches are not touched.
def _columns(table: str) -> set[str]:
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns(table)}


def _has_table(name: str) -> bool:
    return sa.inspect(op.get_bind()).has_table(name)


def upgrade() -> None:
    for name, definition in (
        ("pre_score", "pre_score FLOAT"),
        ("enrich_tries", "enrich_tries INTEGER NOT NULL DEFAULT 0"),
        ("enriched_at", "enriched_at DATETIME"),
    ):
        if name not in _columns("job_matches"):
            op.execute(f"ALTER TABLE job_matches ADD COLUMN {definition}")
    if not _has_table("host_budgets"):
        op.create_table(
            "host_budgets",
            sa.Column("host", sa.String(), primary_key=True),
            sa.Column("revision", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("last_request_at", sa.DateTime(), nullable=True),
            sa.Column("next_allowed_at", sa.DateTime(), nullable=True),
            sa.Column("day", sa.Date(), nullable=True),
            sa.Column("day_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("day_enriched", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("blocked_until", sa.DateTime(), nullable=True),
            sa.Column("block_seconds", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("block_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("block_kind", sa.String(), nullable=True),
            sa.Column("last_kind", sa.String(), nullable=True),
            sa.Column("last_note", sa.String(), nullable=True),
            sa.Column("boot_id", sa.String(), nullable=True),
            sa.Column("mono_at", sa.Float(), nullable=True),
            sa.Column("mono_wait", sa.Float(), nullable=True),
        )
    if not _has_table("search_plan"):
        op.create_table(
            "search_plan",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column(
                "source_id", sa.Integer(),
                sa.ForeignKey("job_sources.id", ondelete="CASCADE"), nullable=False,
            ),
            sa.Column("keyword", sa.String(), nullable=False),
            sa.Column("location", sa.String(), nullable=False),
            sa.Column("page", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("pending", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("requested_at", sa.DateTime(), nullable=True),
            sa.Column("last_fetched_at", sa.DateTime(), nullable=True),
            sa.Column("last_found", sa.Integer(), nullable=True),
            sa.Column("last_new", sa.Integer(), nullable=True),
            sa.Column("fail_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("last_error", sa.String(), nullable=True),
            sa.UniqueConstraint(
                "source_id", "keyword", "location", "page", name="uq_search_plan_item"
            ),
        )
    indexes = {index["name"] for index in sa.inspect(op.get_bind()).get_indexes("search_plan")}
    if "ix_search_plan_pending" not in indexes:
        op.create_index("ix_search_plan_pending", "search_plan", ["pending"])


def downgrade() -> None:
    op.drop_index("ix_search_plan_pending", table_name="search_plan")
    op.drop_table("search_plan")
    op.drop_table("host_budgets")
    for name in ("enriched_at", "enrich_tries", "pre_score"):
        op.execute(f"ALTER TABLE job_matches DROP COLUMN {name}")
