"""Shortlist decisions, confirmed form configuration and the prepare queue.

Revision ID: n01_form_model_shortlist
Revises: a01_job_site_accounts
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "n01_form_model_shortlist"
down_revision: Union[str, Sequence[str], None] = "a01_job_site_accounts"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# SQLite keeps each DDL statement at once, while the revision is recorded at the end. An upgrade
# interrupted in between must be able to run again, or JobPilot could not start any more.
def _columns(table: str) -> set[str]:
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns(table)}


def _add_column(table: str, name: str, definition: str) -> None:
    if name not in _columns(table):
        op.execute(f"ALTER TABLE {table} ADD COLUMN {definition}")


def _create_table(name: str, *columns) -> None:
    if not sa.inspect(op.get_bind()).has_table(name):
        op.create_table(name, *columns)


def _create_index(name: str, table: str, columns: list[str], **options) -> None:
    if name not in {index["name"] for index in sa.inspect(op.get_bind()).get_indexes(table)}:
        op.create_index(name, table, columns, **options)


def upgrade() -> None:
    # Column-level CHECKs avoid rebuilding a parent table with live children.
    _add_column(
        "job_matches", "triage", "triage VARCHAR "
        "CONSTRAINT ck_job_matches_triage CHECK "
        "(triage IS NULL OR triage IN ('apply', 'maybe', 'skip', 'title_only', 'closed'))"
    )
    _add_column(
        "job_matches", "owner_label", "owner_label VARCHAR "
        "CONSTRAINT ck_job_matches_owner_label CHECK "
        "(owner_label IS NULL OR owner_label IN ('want', 'reject'))"
    )
    for name, kind in (
        ("triage_reason", sa.Text()),
        ("triage_quote", sa.Text()),
        ("triage_missing", sa.JSON(none_as_null=True)),
        ("triage_model", sa.String()),
        ("triaged_at", sa.DateTime()),
        ("criteria_hash", sa.String()),
    ):
        if name not in _columns("job_matches"):
            op.add_column("job_matches", sa.Column(name, kind, nullable=True))
    if "criteria" not in _columns("search_settings"):
        op.add_column(
            "search_settings", sa.Column("criteria", sa.JSON(none_as_null=True), nullable=True)
        )

    _create_table(
        "stored_answers",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("meaning", sa.String(), nullable=False),
        sa.Column("value", sa.Text(), nullable=False),
        sa.Column("answer_class", sa.String(), nullable=False),
        sa.Column("language", sa.String(), nullable=True),
        sa.Column("company", sa.String(), nullable=True),
        sa.Column("source", sa.String(), nullable=False),
        sa.Column(
            "confirmed_at",
            sa.DateTime(),
            nullable=False,
            server_default=sa.func.current_timestamp(),
        ),
        sa.Column("review_after", sa.DateTime(), nullable=True),
        sa.CheckConstraint(
            "answer_class IN ('fact', 'changes', 'company', 'written')",
            name="ck_stored_answers_class",
        ),
    )
    _create_table(
        "answer_wordings",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "answer_id",
            sa.Integer(),
            sa.ForeignKey("stored_answers.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("question_norm", sa.Text(), nullable=False),
        sa.Column("options_hash", sa.String(), nullable=False, server_default=""),
        sa.Column("chosen_option", sa.Text(), nullable=True),
        sa.Column("fact_value", sa.Text(), nullable=False),
        sa.Column(
            "approved_at", sa.DateTime(), nullable=False, server_default=sa.func.current_timestamp()
        ),
        sa.UniqueConstraint(
            "answer_id",
            "question_norm",
            "options_hash",
            name="uq_answer_wordings_answer_question_options",
        ),
    )
    _create_table(
        "open_questions",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "job_match_id",
            sa.Integer(),
            sa.ForeignKey("job_matches.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("question", sa.Text(), nullable=False),
        sa.Column("options", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False, server_default="open"),
        sa.Column(
            "created_at", sa.DateTime(), nullable=False, server_default=sa.func.current_timestamp()
        ),
        sa.CheckConstraint(
            "kind IN ('fact', 'consent', 'sensitive')", name="ck_open_questions_kind"
        ),
        sa.CheckConstraint(
            "status IN ('open', 'answered', 'dropped')", name="ck_open_questions_status"
        ),
    )
    _create_index("ix_open_questions_job_match_id", "open_questions", ["job_match_id"])
    _create_table(
        "prepare_requests",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "job_match_id",
            sa.Integer(),
            sa.ForeignKey("job_matches.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "application_id",
            sa.Integer(),
            sa.ForeignKey("applications.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("apply_url", sa.String(), nullable=False),
        sa.Column("host", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False, server_default="queued"),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("model", sa.String(), nullable=True),
        sa.Column("steps", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("seconds", sa.Float(), nullable=False, server_default="0"),
        sa.Column("new_answers", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("target_id", sa.String(), nullable=True),
        sa.Column(
            "requested_at",
            sa.DateTime(),
            nullable=False,
            server_default=sa.func.current_timestamp(),
        ),
        sa.Column("started_at", sa.DateTime(), nullable=True),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.CheckConstraint(
            "status IN ('queued', 'filling', 'ready', 'needs_owner', 'failed', 'closed')",
            name="ck_prepare_requests_status",
        ),
    )
    _create_index(
        "uq_prepare_requests_active_match",
        "prepare_requests",
        ["job_match_id"],
        unique=True,
        sqlite_where=sa.text("status IN ('queued', 'filling', 'ready', 'needs_owner')"),
    )
    _create_index(
        "ix_prepare_requests_status_requested", "prepare_requests", ["status", "requested_at"]
    )
    _create_table(
        "form_model_settings",
        sa.Column("id", sa.Integer(), primary_key=True, server_default="1"),
        sa.Column("mode", sa.String(), nullable=False, server_default="off"),
        sa.Column("url", sa.String(), nullable=False, server_default=""),
        sa.Column("model", sa.String(), nullable=False, server_default=""),
        sa.Column("confirmed_at", sa.DateTime(), nullable=True),
        sa.Column("plain_http_ok", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.CheckConstraint(
            "mode IN ('off', 'auto', 'local', 'claude')", name="ck_form_model_settings_mode"
        ),
        sa.CheckConstraint("id = 1", name="ck_form_model_settings_single_row"),
    )


def downgrade() -> None:
    for table in (
        "form_model_settings",
        "prepare_requests",
        "open_questions",
        "answer_wordings",
        "stored_answers",
    ):
        op.drop_table(table)
    op.execute("ALTER TABLE search_settings DROP COLUMN criteria")
    for name in (
        "owner_label",
        "criteria_hash",
        "triaged_at",
        "triage_model",
        "triage_missing",
        "triage_quote",
        "triage_reason",
        "triage",
    ):
        op.execute(f"ALTER TABLE job_matches DROP COLUMN {name}")
