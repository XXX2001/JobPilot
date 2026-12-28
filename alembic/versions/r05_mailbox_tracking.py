"""Replies read in the JobPilot Chrome: a mail category, and the hosts a form went through.

Revision ID: r05_mailbox_tracking
Revises: q01_remove_adzuna_source
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "r05_mailbox_tracking"
down_revision: Union[str, Sequence[str], None] = "q01_remove_adzuna_source"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_CATEGORY = (
    "category IS NULL OR category IN ('noise', 'rejection', 'offer', "
    "'interview_invite', {}'ats_ack', 'unknown')"
)
CK_CATEGORY = _CATEGORY.format("'info_request', ")
CK_CATEGORY_OLD = _CATEGORY.format("")


def upgrade() -> None:
    columns = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("prepare_requests")}
    # SQLite keeps each statement at once: an interrupted upgrade must be able to run again.
    if "reached_hosts" not in columns:
        op.execute("ALTER TABLE prepare_requests ADD COLUMN reached_hosts JSON")
    with op.batch_alter_table("gmail_messages", recreate="always") as batch:
        batch.drop_constraint("ck_gmail_messages_category", type_="check")
        batch.create_check_constraint("ck_gmail_messages_category", CK_CATEGORY)


def downgrade() -> None:
    op.execute("UPDATE gmail_messages SET category = 'unknown' WHERE category = 'info_request'")
    with op.batch_alter_table("gmail_messages", recreate="always") as batch:
        batch.drop_constraint("ck_gmail_messages_category", type_="check")
        batch.create_check_constraint("ck_gmail_messages_category", CK_CATEGORY_OLD)
    op.execute("ALTER TABLE prepare_requests DROP COLUMN reached_hosts")
