"""A posting whose plain read gave no text twice in a row waits 14 days before it is tried again (docs/PRD.md 39.6; the
owner, 2026-12-09: "Go with your recommendations").

Adds two nullable columns to `js_postings`: `no_text_reads` (how many plain reads in a row gave no text for a reason that
means the page holds no posting) and `no_text_note` (the words saying so and when it is tried next, for the role's
Followup needed note). Both start empty and nothing existing is read or written. Added only if missing. Forward only.

Revision ID: 0212
Revises: 0211
"""

import sqlalchemy as sa
from alembic import op

revision = "0212"
down_revision = "0211"
branch_labels = None
depends_on = None


def upgrade() -> None:
    have = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("js_postings")}
    if "no_text_reads" not in have:
        op.add_column("js_postings", sa.Column("no_text_reads", sa.Integer(), nullable=True))
    if "no_text_note" not in have:
        op.add_column("js_postings", sa.Column("no_text_note", sa.Text(), nullable=True))


def downgrade() -> None:
    # Forward only.
    pass
