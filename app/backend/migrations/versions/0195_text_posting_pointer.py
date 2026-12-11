"""Two text layers: the pointers that let a role's text live in its posting's cleansed copy (docs/PRD.md 58; the owner,
2026-11-25: "yes build it").

Adds two nullable columns and nothing else, with no rewrite and no value written:

- `js_opportunities.text_posting_id`: the posting whose current cleansed copy is the role's text. No foreign key, like
  `js_postings.current_cleansed_id`: a posting that is deleted leaves a pointer to nothing, and a pointer to nothing is
  no text. Empty for every role until the clear pass sets it.
- `js_postings.text_let_go_at`: when the text a posting held was let go (`postings/text.py` `let_go`), so a
  posting whose text was taken away on purpose can be told from one that never had any. Empty for every posting.

Added only if missing (a database made by the models before Alembic reached this revision already has them). Forward
only.

Revision ID: 0195
Revises: 0194
"""

import sqlalchemy as sa
from alembic import op

revision = "0195"
down_revision = "0194"
branch_labels = None
depends_on = None


def _add(table: str, column: sa.Column) -> None:
    have = {c["name"] for c in sa.inspect(op.get_bind()).get_columns(table)}
    if column.name not in have:
        op.add_column(table, column)


def upgrade() -> None:
    _add("js_opportunities", sa.Column("text_posting_id", sa.Uuid(), nullable=True))
    _add("js_postings", sa.Column("text_let_go_at", sa.DateTime(timezone=True), nullable=True))
