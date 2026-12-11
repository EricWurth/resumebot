"""A record of which hosts sit behind Cloudflare (docs/PRD.md 30; the owner, 2026-11-24: "yes, record it").

Adds `js_cloudflare_hosts`: one row for each host whose answers carried a `cf-ray` header or `server: cloudflare`, with
when it was last seen so. Where to look says "Behind Cloudflare" on a site's row. The table starts empty and nothing
existing is read or written. Made only if missing (a database made by the models before Alembic reached this revision
already has it). Forward only.

Revision ID: 0191
Revises: 0190
"""

import sqlalchemy as sa
from alembic import op

revision = "0191"
down_revision = "0190"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if "js_cloudflare_hosts" in set(sa.inspect(op.get_bind()).get_table_names()):
        return
    op.create_table(
        "js_cloudflare_hosts",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("owner", sa.String(80), nullable=False),
        sa.Column("host", sa.String(300), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("owner", "host", name="uq_js_cloudflare_hosts_owner_host"),
    )
