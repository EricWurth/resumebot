"""A stored process version that no longer loads can be marked archived (found 2026-12-03, night study: 28 stored
versions of four processes, which a release renamed what they name, wrote 28 warnings on every reload).

Adds one nullable column, `proc_versions.archived_at`, and writes no value: which rows no longer load is known only to
the process engine, so the start-up step `archive_dead` marks them. No row is deleted or edited. Added only if missing.
Plain DDL, no app imports. Forward only.

Revision ID: 0206
Revises: 0205
"""

import sqlalchemy as sa
from alembic import op

revision = "0206"
down_revision = "0205"
branch_labels = None
depends_on = None


def upgrade() -> None:
    have = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("proc_versions")}
    if "archived_at" not in have:
        op.add_column("proc_versions", sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True))
