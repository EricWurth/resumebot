"""The day's mark that a robots.txt could not be read is kept in the data, so a restart does not ask again (the owner,
2026-11-28: an unreadable robots.txt allows everything for the rest of the day and is asked once; found 2026-12-01: the
mark lived in memory, and the engine restarts hourly).

Adds one nullable column, `js_robots_copies.unread_at`, and writes no value. Added only if missing. Forward only.

Revision ID: 0203
Revises: 0202
"""

import sqlalchemy as sa
from alembic import op

revision = "0203"
down_revision = "0202"
branch_labels = None
depends_on = None


def upgrade() -> None:
    have = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("js_robots_copies")}
    if "unread_at" not in have:
        op.add_column("js_robots_copies", sa.Column("unread_at", sa.DateTime(timezone=True), nullable=True))
