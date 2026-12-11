"""The posting's extracted description, kept once at the raw layer: `js_raw_postings.text` (database plan, W5).

A raw row's `parsed` held the posting's whole text beside the same text in the index and the cleansed copy. New rows
keep the text in this nullable column instead and `parsed` no longer repeats it; the loaders put it back into the
parse the cleaner is given. Every existing row stays NULL and still reads as before (its text is in `parsed`). One
`ADD COLUMN`, no rewrite. Made only if missing (a database made from the models already has it). Forward only.

Revision ID: 0186
Revises: 0185
"""

import sqlalchemy as sa
from alembic import op

revision = "0186"
down_revision = "0185"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    if "text" not in {c["name"] for c in sa.inspect(bind).get_columns("js_raw_postings")}:
        bind.execute(sa.text("ALTER TABLE js_raw_postings ADD COLUMN text TEXT"))


def downgrade() -> None:
    pass
