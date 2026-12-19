"""An index for the day's count of analyses begun (docs/spec/backlog/performance-plan.md, wave 2).

The deck's snapshot (`pipeline/deck.analyses_begun_today`) and the pool's research room count the roles whose analysis
began since the day's start (`analysis_asked_at`), and scanned the whole table for it: about 3,000 of 80,000 roles have
the column set. One partial index, `ix_js_opportunities_owner_asked`, on the owner and the time, only for the roles
that have one. Kept because it was measured to pay on the shape of the live table (a count that read every row reads the
index) at a write cost of about 6% on the one update that sets the column; the commit that adds this file has the
numbers. The statements write the condition the index holds. Made only if missing (a database made by the models has
it), and analysed once at once. Adds an index only. Forward only.

Revision ID: 0218
Revises: 0217
"""

import sqlalchemy as sa
from alembic import op

revision = "0218"
down_revision = "0217"
branch_labels = None
depends_on = None

NAME = "ix_js_opportunities_owner_asked"
STATEMENT = ("CREATE INDEX ix_js_opportunities_owner_asked ON js_opportunities (owner, analysis_asked_at) "
             "WHERE analysis_asked_at IS NOT NULL")


def upgrade() -> None:
    bind = op.get_bind()
    have = {name for (name,) in bind.execute(sa.text("SELECT name FROM sqlite_master WHERE type = 'index'"))}
    if NAME not in have:
        bind.execute(sa.text(STATEMENT))
        bind.execute(sa.text(f"ANALYZE {NAME}"))


def downgrade() -> None:
    # Forward only.
    pass
