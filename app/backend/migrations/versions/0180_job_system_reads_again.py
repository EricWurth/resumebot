"""The reads that fell to unreadable when the page browser became the default come back (the owner, 2026-11-21).

From 2026-11-20 a job system's posting was never read when its host was read in the page browser: the read settled
`unreadable` on the job system's generic note without asking the job system or the page. Each such `read` item that is
waiting or stuck on that note is made fresh: its tries and last result are cleared and it is due now. A role a stuck item
had left a note on loses that note. Nothing is touched but those items (the note is the one code writes only for a link
on a job system) and the notes of the roles they belong to. Forward only.

Revision ID: 0180
Revises: 0179
"""

import sqlalchemy as sa
from alembic import op

revision = "0180"
down_revision = "0179"
branch_labels = None
depends_on = None

NOTE = "the job system's own answer gave no whole text"


def upgrade() -> None:
    bind = op.get_bind()
    tables = set(sa.inspect(bind).get_table_names())
    if "js_browser_items" not in tables:
        return
    like = {"note": f"{NOTE}%"}
    if "js_opportunities" in tables:
        bind.execute(sa.text(
            "UPDATE js_opportunities SET browser_note = NULL WHERE browser_note LIKE :note AND id IN ("
            "SELECT role_id FROM js_browser_items WHERE kind = 'read' AND state = 'stuck' "
            "AND last_result = 'unreadable' AND last_note LIKE :note)"), like)
    bind.execute(sa.text(
        "UPDATE js_browser_items SET state = 'waiting', tries = 0, last_result = NULL, last_note = NULL, "
        "next_at = CURRENT_TIMESTAMP, code_at = NULL WHERE kind = 'read' AND state IN ('waiting', 'stuck') "
        "AND last_result = 'unreadable' AND last_note LIKE :note"), like)
