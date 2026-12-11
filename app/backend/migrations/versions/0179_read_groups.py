"""The page pace is kept for each read group, not each domain (the owner, 2026-11-20: "every night we can start at 1 ...
blend them within job systems").

Adds `js_read_groups`: for each read group of an owner (a job system's sites together, any other site by itself) the
time of its next page, the natural pace's two counts (as migration 0178 put them on the domain) and the requests its
reads made last night. The table starts empty: a group begins its rhythm afresh, and the domain's own record keeps its
cooling, stops and refusals. Made only if missing (a database made by the models before Alembic reached this revision
already has it). Forward only.

Revision ID: 0179
Revises: 0178
"""

import sqlalchemy as sa
from alembic import op

revision = "0179"
down_revision = "0178"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if "js_read_groups" in set(sa.inspect(op.get_bind()).get_table_names()):
        return
    op.create_table(
        "js_read_groups",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("owner", sa.String(80), nullable=False),
        sa.Column("group_key", sa.String(300), nullable=False),
        sa.Column("next_page_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("pages_since_break", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("break_after", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_requests", sa.Integer(), nullable=False, server_default="0"),
        sa.UniqueConstraint("owner", "group_key", name="uq_js_read_groups_owner_group"),
    )
