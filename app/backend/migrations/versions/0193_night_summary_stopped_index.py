"""The postings a night's report counts as screened out, by gate: `ix_js_postings_owner_night_stopped`.

`night.summary` counts, for one night, the postings a gate or the title check stopped before a role was made of them
(`opportunity_id` null, `filtered_at` and `filtered_by` set), grouped by gate and judge. With no index for it SQLite
chose the by-role index and read every posting that has no role (about 0.8 s warm and several seconds cold on a large
database, a timeout under load). The index holds only those postings, by owner and first seen, with the gate and the
judge, so the count reads the night's slice of it and no table row.

Made only if missing, so a second run, or a file made from the models, changes nothing. Forward only.

Revision ID: 0193
Revises: 0192
"""

import sqlalchemy as sa
from alembic import op

revision = "0193"
down_revision = "0192"
branch_labels = None
depends_on = None

NAME = "ix_js_postings_owner_night_stopped"


def upgrade() -> None:
    bind = op.get_bind()
    if NAME in {i["name"] for i in sa.inspect(bind).get_indexes("js_postings")}:
        return
    bind.execute(sa.text(
        f"CREATE INDEX {NAME} ON js_postings (owner, first_seen, stop_gate, judged_by) "
        "WHERE opportunity_id IS NULL AND filtered_at IS NOT NULL AND filtered_by IS NOT NULL"))


def downgrade() -> None:
    pass
