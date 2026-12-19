"""The first words of a posting's sections, kept with its cleansed copy (the accuracy plan's F1 layer c, 2026-12-12).

Adds one nullable JSON column to `js_cleansed_postings`, `sections`: for a text the requirement cut finds no line in,
the sections the ranker named by their first words, so the analyst's line split can cut the same text at them. Starts
empty (None); nothing existing is read or written. Made only if missing. Forward only.

Revision ID: 0217
Revises: 0216
"""

import sqlalchemy as sa
from alembic import op

revision = "0217"
down_revision = "0216"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if "sections" not in {c["name"] for c in inspector.get_columns("js_cleansed_postings")}:
        op.add_column("js_cleansed_postings", sa.Column("sections", sa.JSON(), nullable=True))


def downgrade() -> None:
    # Forward only.
    pass
