"""A seat run keeps how much of its input was cache, and Launch's row keeps its runs' records (the owner, 2026-12-01:
"yes, add the KPIs").

Adds one nullable JSON column to `js_go_runs`, `kpi` (`{"runs": [...]}`: the times and counts of Launch's last runs),
empty for every row there.

It also adds two integer columns to `js_seat_runs`, `cache_read_tokens` and `cache_write_tokens`, each 0 for every run
made
before: the part of the run's input tokens read from the prompt cache and the part written to it, so a packet's
token figures can be split into fresh input, cache read, cache write and output. Added only if missing (a database
made by the models before Alembic reached this revision has them). Forward only.

Revision ID: 0201
Revises: 0200
"""

import sqlalchemy as sa
from alembic import op

revision = "0201"
down_revision = "0200"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if "kpi" not in {c["name"] for c in inspector.get_columns("js_go_runs")}:
        op.add_column("js_go_runs", sa.Column("kpi", sa.JSON(), nullable=True))
    have = {c["name"] for c in inspector.get_columns("js_seat_runs")}
    for name in ("cache_read_tokens", "cache_write_tokens"):
        if name not in have:
            op.add_column("js_seat_runs", sa.Column(name, sa.Integer(), nullable=False, server_default="0"))
