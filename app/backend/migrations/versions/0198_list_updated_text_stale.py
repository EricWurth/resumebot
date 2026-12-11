"""A job system's list says when a posting changed, and a change after its text was read marks the text stale (docs/PRD.md
28.8a; the owner, 2026-11-27: "yes to all4").

Adds two nullable columns to `js_postings`: `listed_updated_at` (the time the list last said the posting changed, for a
system whose runbook names the field) and `text_stale_at` (when the list said it changed after the text was read, so the
text is read again). Both start empty and nothing existing is read or written. Added only if missing (a database made by
the models before Alembic reached this revision has them). Forward only.

Revision ID: 0198
Revises: 0197
"""

import sqlalchemy as sa
from alembic import op

revision = "0198"
down_revision = "0197"
branch_labels = None
depends_on = None


def upgrade() -> None:
    have = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("js_postings")}
    for name in ("listed_updated_at", "text_stale_at"):
        if name not in have:
            op.add_column("js_postings", sa.Column(name, sa.DateTime(timezone=True), nullable=True))
