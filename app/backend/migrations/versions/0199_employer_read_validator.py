"""An employer's board keeps the validator its job system's host sent with the list (docs/PRD.md 28.8b; the owner,
2026-11-27: "yes to all4").

Adds one nullable JSON column to `js_employers`, `read_validator` (`{url, etag, modified, at}`), sent back with the next
nights' reads of an unpaged list until the next full read, so a host that answers "not modified" sends nothing. It starts
empty and nothing existing is read or written. Added only if missing (a database made by the models before Alembic
reached this revision has it). Forward only.

Revision ID: 0199
Revises: 0198
"""

import sqlalchemy as sa
from alembic import op

revision = "0199"
down_revision = "0198"
branch_labels = None
depends_on = None


def upgrade() -> None:
    have = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("js_employers")}
    if "read_validator" not in have:
        op.add_column("js_employers", sa.Column("read_validator", sa.JSON(), nullable=True))
