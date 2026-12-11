"""Which role each packet folder was made for, held by the app (the owner, 2026-12-07; docs/PRD.md path 10).

Adds `js_packet_folders`: one row for each (owner, packet folder, folder name) with the role it was made for, in place of
the hidden `.role_folders.json` the app read back from the packet folder. The old file is read once, the first time the
app saves into a packet folder that has no rows, to carry its entries over; it is never read after. Added only if
missing. Forward only.

Revision ID: 0210
Revises: 0209
"""

import sqlalchemy as sa
from alembic import op

revision = "0210"
down_revision = "0209"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if "js_packet_folders" in set(sa.inspect(op.get_bind()).get_table_names()):
        return
    op.create_table(
        "js_packet_folders",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("owner", sa.String(80), nullable=False),
        sa.Column("root", sa.Text(), nullable=False),
        sa.Column("folder", sa.Text(), nullable=False),
        sa.Column("role_key", sa.String(64), nullable=False),
        sa.UniqueConstraint("owner", "root", "folder", name="uq_js_packet_folders_key"),
    )
