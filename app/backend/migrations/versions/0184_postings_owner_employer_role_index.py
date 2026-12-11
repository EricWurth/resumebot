"""An index on the postings of roles, by owner and employer (`js_postings (owner, employer_id)`, the Employers read).

The Employers read counts, per employer, the postings that became a role. With no index on the employer for those, it
read the owner's whole table of postings (0.86 to 2.1 s on 226 thousand rows, the one slow read a user sees). This index
holds only the postings that have a role (`opportunity_id IS NOT NULL`), so it is small and the read finds an
employer's few at once. No row is read or changed.

Made only if missing (a database made by the models before Alembic reached this revision already has it). Forward
only. The statement is valid on SQLite and on Postgres alike.

Revision ID: 0184
Revises: 0183
"""

import sqlalchemy as sa
from alembic import op

revision = "0184"
down_revision = "0183"
branch_labels = None
depends_on = None

#: Written once here and in `app.jobsearch.models.JobPosting`, which must say the same.
NAME = "ix_js_postings_owner_employer_role"
COLUMNS = ["owner", "employer_id"]


def add_index(bind) -> None:
    bind.execute(sa.text(
        f"CREATE INDEX IF NOT EXISTS {NAME} ON js_postings ({', '.join(COLUMNS)}) WHERE opportunity_id IS NOT NULL"))


def upgrade() -> None:
    add_index(op.get_bind())


def downgrade() -> None:
    pass
