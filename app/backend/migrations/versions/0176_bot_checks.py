"""A record of every bot check a host showed the app (docs/PRD.md 28.x and 30; the owner, 2026-11-20: "I am seeing a lot
of cloudflare warnings. We should track how often that is happening on sites, as part of failure tracking.").

Adds `js_bot_checks`: one row for each bot check (a challenge, CAPTCHA or Cloudflare-style page), with the host, when,
and which way the app was reading (`code`, `recipe`, `session` or `board_browser`). Where to look counts a site's rows of
the last 14 days. The table starts empty and nothing existing is read or written. Made only if missing (a database made
by the models before Alembic reached this revision already has it). Forward only.

Revision ID: 0176
Revises: 0175
"""

import sqlalchemy as sa
from alembic import op

revision = "0176"
down_revision = "0175"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if "js_bot_checks" in set(sa.inspect(op.get_bind()).get_table_names()):
        return
    op.create_table(
        "js_bot_checks",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("owner", sa.String(80), nullable=False),
        sa.Column("host", sa.String(300), nullable=False),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("via", sa.String(20), nullable=False),
    )
    op.create_index("ix_js_bot_checks_owner_at", "js_bot_checks", ["owner", "at"])
