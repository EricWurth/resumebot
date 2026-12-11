"""A record of every board read (docs/PRD.md 28.17, 50.5; the owner, 2026-12-09: "Yeah, add tools to measure this.").

Adds `js_board_reads`: one row for each board a read finished, with its job system, the owner's day, when it began and
ended, what came of it (listed, new, closed), how long it read and waited, and what the day's order said of it: the
board's days unread when the order was drawn (empty for one never read) and its place in its group's order. Added only
if missing. Nothing existing is read or written. Forward only.

Revision ID: 0213
Revises: 0212
"""

import sqlalchemy as sa
from alembic import op

revision = "0213"
down_revision = "0212"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if "js_board_reads" in set(sa.inspect(op.get_bind()).get_table_names()):
        return
    op.create_table(
        "js_board_reads",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("owner", sa.String(80), nullable=False),
        sa.Column("employer_id", sa.Uuid(), nullable=False),
        sa.Column("job_system", sa.String(80), nullable=False),
        sa.Column("owner_day", sa.Date(), nullable=False),
        sa.Column("started_at", sa.DateTime(), nullable=False),
        sa.Column("ended_at", sa.DateTime(), nullable=False),
        sa.Column("result", sa.String(20), nullable=False),
        sa.Column("listed", sa.Integer(), nullable=False),
        sa.Column("new", sa.Integer(), nullable=False),
        sa.Column("closed", sa.Integer(), nullable=False),
        sa.Column("read_s", sa.Float(), nullable=True),
        sa.Column("turn_wait_s", sa.Float(), nullable=True),
        sa.Column("days_unread", sa.Float(), nullable=True),
        sa.Column("position", sa.Integer(), nullable=False),
    )
    op.create_index("ix_js_board_reads_owner_day", "js_board_reads", ["owner", "owner_day"])


def downgrade() -> None:
    # Forward only.
    pass
