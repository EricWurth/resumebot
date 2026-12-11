"""The owner's yes on an AI-aimed posting ask (docs/PRD.md 43.11; the owner, 2026-12-09).

Adds one nullable JSON column to `js_opportunities`: `posting_asks_yes`, the normalized text of each AI-aimed ask the
owner chose to include on that role. It is kept apart from `analysis`, which a new research writes whole. Starts empty;
nothing existing is read or written. Added only if missing. Forward only.

Revision ID: 0214
Revises: 0213
"""

import sqlalchemy as sa
from alembic import op

revision = "0214"
down_revision = "0213"
branch_labels = None
depends_on = None


def upgrade() -> None:
    have = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("js_opportunities")}
    if "posting_asks_yes" not in have:
        op.add_column("js_opportunities", sa.Column("posting_asks_yes", sa.JSON(), nullable=True))


def downgrade() -> None:
    # Forward only.
    pass
