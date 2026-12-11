"""One kept copy of each host's robots.txt (docs/PRD.md 28; the owner, 2026-11-27: "we read it ONCE when we draw up the
runbook for the site. not every time.").

Adds `js_robots_copies`: one row for each host whose robots.txt the app has read, with the file (or none, when the site
answered that it has none) and when it was read. The nightly reads follow the kept copy and never ask for the file
again. The table starts empty and nothing existing is read or written. Made only if missing (a database made by the
models before Alembic reached this revision already has it). Forward only.

Revision ID: 0197
Revises: 0196
"""

import sqlalchemy as sa
from alembic import op

revision = "0197"
down_revision = "0196"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if "js_robots_copies" in set(sa.inspect(op.get_bind()).get_table_names()):
        return
    op.create_table(
        "js_robots_copies",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("owner", sa.String(80), nullable=False),
        sa.Column("host", sa.String(300), nullable=False),
        sa.Column("body", sa.Text(), nullable=True),
        sa.Column("read_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("owner", "host", name="uq_js_robots_copies_owner_host"),
    )
