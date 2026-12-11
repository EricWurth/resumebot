"""Two covering indexes for the Where to look read (`sites/where_view.py`, `roles_by_source`).

The page reads every kept role's links and every posting that became a role (employer, job system, closed or not).
Both statements found their rows in an index and then went to the table for each row (16 thousand roles and 17
thousand postings, a wide row each, 6 to 8 seconds on a cold file with 70 thousand roles and 246 thousand postings).
These indexes hold the columns the statements select, so the plans are covering and read no table row: 8.2 seconds to
4.2 cold and 2.7 to 1.9 warm on a copy of the live data. No row is read or changed.

Each holds the always-true `owner > ''` in its condition (not the `<>` of the search's index), and the Where to look
read names it, so no other statement's plan changes: the Employers read keeps `ix_js_postings_owner_employer_role`.

Made only if missing (a database made by the models before Alembic reached this revision already has them). Forward
only. The statements are valid on SQLite and on Postgres alike.

Revision ID: 0192
Revises: 0191
"""

import sqlalchemy as sa
from alembic import op

revision = "0192"
down_revision = "0191"
branch_labels = None
depends_on = None

#: Written once here and in `app.jobsearch.models` (`JobPosting`, `Opportunity`), which must say the same.
POSTINGS = "ix_js_postings_owner_role_source"
ROLES = "ix_js_opportunities_owner_links"


def add_indexes(bind) -> None:
    bind.execute(sa.text(
        f"CREATE INDEX IF NOT EXISTS {POSTINGS} ON js_postings (owner, opportunity_id, employer_id, ats, closed_at) "
        "WHERE opportunity_id IS NOT NULL AND owner > ''"))
    bind.execute(sa.text(
        f"CREATE INDEX IF NOT EXISTS {ROLES} ON js_opportunities "
        "(owner, status, created_at DESC, id, board_url, url, apply_url) WHERE owner > ''"))


def upgrade() -> None:
    add_indexes(op.get_bind())


def downgrade() -> None:
    pass
