"""Indexes for the reads the measurement of 2026-12-10 found scanning (docs/spec/backlog/performance-plan.md, 2D).

Four indexes, each kept only because it was measured to pay on a copy of the live data and its write cost was measured
on the table it is on (the commit that adds this file has the numbers):

- `ix_js_stage_moves_applications`: the moves to Applied or Active Discussion (78 of 312,000), by role. The employer
  gap reads them (`browser/go_checks._gap`); it scanned every move.
- `ix_trail_events_role_lines`: the lines about a role, by role and time. A role's page reads them
  (`pipeline/page.timeline`); it scanned every line of the history.
- `ix_js_opportunities_owner_read`: for each role with a Second Impression, whether it graded something of the posting
  and the place the analyst stated, held in the index so the turn does not parse each role's research for them.
- `ix_js_opportunities_owner_not_found`: the roles whose posting the app gave up on (about twenty).

The statements that use them write the same text as each index (`jsonsql`, `analysis.graded_something`); the models
declare the same indexes. Each is made only if missing (a database made by the models has them), and each is analysed
once at once, so the planner has its figures on the first turn. Add indexes only. Forward only.

Revision ID: 0215
Revises: 0214
"""

import sqlalchemy as sa
from alembic import op

revision = "0215"
down_revision = "0214"
branch_labels = None
depends_on = None

_READ = ("(coalesce(json_extract(analysis, '$.required'), '[]') != '[]'), "
         "(coalesce(json_extract(analysis, '$.preferred'), '[]') != '[]'), "
         "(coalesce(json_extract(analysis, '$.responsibilities'), '[]') != '[]'), "
         "CAST(json_extract(analysis, '$.place') AS VARCHAR)")

#: (index, table, the statement that makes it).
INDEXES = (
    ("ix_js_stage_moves_applications", "js_stage_moves",
     "CREATE INDEX ix_js_stage_moves_applications ON js_stage_moves (role_id, at) "
     "WHERE to_status IN ('applied', 'active_discussion')"),
    ("ix_trail_events_role_lines", "trail_events",
     "CREATE INDEX ix_trail_events_role_lines ON trail_events (owner, link_id, at) WHERE link_kind = 'opportunity'"),
    ("ix_js_opportunities_owner_read", "js_opportunities",
     f"CREATE INDEX ix_js_opportunities_owner_read ON js_opportunities (owner, id, {_READ}) "
     "WHERE analysis_state = 'done' AND CAST(json_extract(analysis, '$.deck_read') AS BOOLEAN) IS 1"),
    ("ix_js_opportunities_owner_not_found", "js_opportunities",
     "CREATE INDEX ix_js_opportunities_owner_not_found ON js_opportunities (owner, analysis_state) "
     "WHERE json_extract(analysis, '$.posting_not_found') IS NOT NULL"),
)


def upgrade() -> None:
    bind = op.get_bind()
    have = {name for (name,) in bind.execute(sa.text("SELECT name FROM sqlite_master WHERE type = 'index'"))}
    for name, _table, statement in INDEXES:
        if name not in have:
            bind.execute(sa.text(statement))
            bind.execute(sa.text(f"ANALYZE {name}"))


def downgrade() -> None:
    # Forward only.
    pass
