"""Indexes on the columns that name a posting (the owner, 2026-12-05, "yes, build all of it": a merge held the write
turn 100 seconds).

`js_opportunities.text_posting_id` (the posting a role takes its text from) is asked by every delete of a posting, and
had no index: it read every role. The index holds only the roles that name one.

`trail_events` had no index on the employer a line is about: a merge points the lines of the record it deletes at the
one it keeps, and read the whole history to find them. The index holds only the lines that name an employer.

`js_raw_postings.posting_id` (set free when its posting goes) and `js_browser_items.posting_id` (deleted with it) are
foreign keys to `js_postings` with no index, so deleting one posting read every raw row and every item to find the
ones that name it: a quarter of a second for each posting an employer merge folded into its twin, 73 of them in one
turn. Each index is made only if missing (a database made by the models before Alembic reached this revision has them).
Add indexes only. Forward only.

Revision ID: 0208
Revises: 0207
"""

import sqlalchemy as sa
from alembic import op

revision = "0208"
down_revision = "0207"
branch_labels = None
depends_on = None

INDEXES = (("ix_js_raw_postings_posting_id", "js_raw_postings"),
           ("ix_js_browser_items_posting_id", "js_browser_items"))
TEXT_POSTING = "ix_js_opportunities_text_posting"
EMPLOYER_LINES = "ix_trail_events_employer_lines"


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    for name, table in INDEXES:
        if name not in {i["name"] for i in inspector.get_indexes(table)}:
            op.create_index(name, table, ["posting_id"])
    if TEXT_POSTING not in {i["name"] for i in inspector.get_indexes("js_opportunities")}:
        where = sa.text("text_posting_id IS NOT NULL")
        op.create_index(TEXT_POSTING, "js_opportunities", ["owner", "text_posting_id"], sqlite_where=where,
                        postgresql_where=where)
    if EMPLOYER_LINES not in {i["name"] for i in inspector.get_indexes("trail_events")}:
        op.create_index(EMPLOYER_LINES, "trail_events", ["owner", "link_id"],
                        sqlite_where=sa.text("link_kind = 'employer'"),
                        postgresql_where=sa.text("link_kind = 'employer'"))
