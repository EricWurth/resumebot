"""The natural pace's state for each domain (the owner, 2026-11-20: "make the other sites' reads natural too. these rules
should be our default").

Adds `pages_since_break` and `break_after` to the browser's per-domain record: the pages loaded at the domain since its
last break, and the count after which the next break is due (0: not drawn yet), so the queue's sessions, the code-first
worker and the page recipes all keep one rhythm for a domain (`fetch/natural.py`). Every row starts at 0. Added only
if missing (a database made by the models before Alembic reached this revision already has them). Forward only.

Revision ID: 0178
Revises: 0177
"""

import sqlalchemy as sa
from alembic import op

revision = "0178"
down_revision = "0177"
branch_labels = None
depends_on = None


def upgrade() -> None:
    have = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("js_browser_domains")}
    for name in ("pages_since_break", "break_after"):
        if name not in have:
            op.add_column("js_browser_domains",
                          sa.Column(name, sa.Integer(), nullable=False, server_default="0"))
