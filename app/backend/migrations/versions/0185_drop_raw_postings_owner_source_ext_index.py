"""Drop `ix_js_raw_postings_owner_source_ext`, which no query uses.

The index on `js_raw_postings (owner, source_id, ext_id)` is a prefix of both the table's unique key
(`uq_js_raw_postings_body`, owner, source_id, ext_id, kind, body_sha256) and `ix_js_raw_postings_newest`, so every
read by that address is served by one of those and the index only slowed each insert. No row is read or changed.

Dropped only if present (a database made by the models after this revision never had it). Forward only. The
statement is valid on SQLite and on Postgres alike.

Revision ID: 0185
Revises: 0184
"""

import sqlalchemy as sa
from alembic import op

revision = "0185"
down_revision = "0184"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.get_bind().execute(sa.text("DROP INDEX IF EXISTS ix_js_raw_postings_owner_source_ext"))


def downgrade() -> None:
    pass
