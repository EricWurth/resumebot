"""Each read group keeps how many boards its last night's read finished (the owner, 2026-12-03, "1. B").

`js_read_groups.last_boards` sits beside `last_requests`: the next night sizes a job system's planned requests as the
larger of last night's requests and the boards owed times the requests a board took (`fetch/groups.py`, `Night.expect`).
Every row starts at 0, which plans as before. Add column only. Forward only.

Revision ID: 0207
Revises: 0206
"""

import sqlalchemy as sa
from alembic import op

revision = "0207"
down_revision = "0206"
branch_labels = None
depends_on = None


def upgrade() -> None:
    have = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("js_read_groups")}
    if "last_boards" not in have:
        op.add_column("js_read_groups",
                      sa.Column("last_boards", sa.Integer(), nullable=False, server_default="0"))
