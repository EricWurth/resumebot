"""An index on the roles by owner, employer and status (`js_opportunities (owner, employer_id, status)`, the Employers
open count).

The Employers list counts the employers that have an open role: per employer, an EXISTS over the roles whose status is
an open one. The index it used, (owner, employer_id, company), lacks the status, so each role's table row was read
(95 to 180 ms warm, about 1.6 s cold, measured on a copy of the live database). With the status in the index the count
searches the index and no longer reads each role's table row for the status (the plan is not marked covering, and no
figure for the new time is recorded). About 3.6 MB. The existing index is left alone. No row is read or changed.

Made only if missing (a database made by the models before Alembic reached this revision already has it). Forward
only. The statement is valid on SQLite and on Postgres alike.

Revision ID: 0187
Revises: 0186
"""

import sqlalchemy as sa
from alembic import op

revision = "0187"
down_revision = "0186"
branch_labels = None
depends_on = None

#: Written once here and in `app.jobsearch.models.Opportunity`, which must say the same.
NAME = "ix_js_opportunities_owner_employer_status"
COLUMNS = ["owner", "employer_id", "status"]


def add_index(bind) -> None:
    bind.execute(sa.text(f"CREATE INDEX IF NOT EXISTS {NAME} ON js_opportunities ({', '.join(COLUMNS)})"))


def upgrade() -> None:
    add_index(op.get_bind())


def downgrade() -> None:
    pass
