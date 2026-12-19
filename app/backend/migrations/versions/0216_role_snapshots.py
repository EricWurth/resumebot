"""The matcher's numbers at the owner's decisions and opens (the accuracy plan's 0B, the owner, 2026-12-12).

Adds one nullable JSON column to `js_stage_moves`, `snapshot` (what the matcher said of the role when the owner moved
it), and a table, `js_role_opens` (one row each time Launch or the role's page opened a role, with the same snapshot).
Both start empty; nothing existing is read or written, and no screen shows them. Each is made only if missing. Forward
only.

Revision ID: 0216
Revises: 0215
"""

import sqlalchemy as sa
from alembic import op

revision = "0216"
down_revision = "0215"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if "snapshot" not in {c["name"] for c in inspector.get_columns("js_stage_moves")}:
        op.add_column("js_stage_moves", sa.Column("snapshot", sa.JSON(), nullable=True))
    if "js_role_opens" not in inspector.get_table_names():
        op.create_table(
            "js_role_opens",
            sa.Column("id", sa.Uuid(), primary_key=True),
            sa.Column("owner", sa.String(80), nullable=False),
            sa.Column("role_id", sa.Uuid(), sa.ForeignKey(
                "js_opportunities.id", ondelete="CASCADE", name="fk_js_role_opens_role_id"), nullable=False),
            sa.Column("at", sa.DateTime(), nullable=False),
            sa.Column("how", sa.String(10), nullable=False),
            sa.Column("snapshot", sa.JSON(), nullable=True),
        )
        op.create_index("ix_js_role_opens_role_at", "js_role_opens", ["role_id", "at"])


def downgrade() -> None:
    # Forward only.
    pass
