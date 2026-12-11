"""Each install's Follow up grid is made from the hours its browser queue has today (the owner, 2026-12-03: "yes to the
split").

Follow up is a scheduled mission of its own: the code-only part of the browser's queue (the source, read and listing
items of the roles in Followup needed) follows a 7 x 24 grid of its own (`Settings.run_hours["followup"]`), and Read in
your browser's grid governs the session and browser work alone. Every saved settings version (`profile_versions`, kind
`settings`) that holds `run_hours` and no `followup` grid gets one: the cells its Read in your browser grid has, or, when
it has none (or none that is a grid), 1 to 7 AM every day. Each owner changed is told once, in a notification. A version
that already holds the grid, or has no `run_hours` (it reads every grid from its default), is never changed, so a second
run changes nothing. Plain SQL and JSON, no app code. Forward only.

Revision ID: 0205
Revises: 0204
"""

import json
import uuid
from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op

revision = "0205"
down_revision = "0204"
branch_labels = None
depends_on = None

WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
NOTICE_KEY = "followup-grid"
NOTICE_TITLE = "Follow up has its own schedule"
NOTICE_BODY = (
    "Follow up now has its own schedule: it was given the hours Read in your browser has. It is the part of the browser "
    "queue the app's own code does for roles in Followup needed, and Read in your browser now governs the sessions' "
    "work alone. Both use one page browser, so hours that overlap share it. You can change either grid on the "
    "Schedule tab.")


def _grid_of(raw: object) -> dict[str, list[int]] | None:
    """A stored grid as the settings read it (weekday names to whole hours 0 to 23), None when it is no grid."""
    if not isinstance(raw, dict):
        return None
    out: dict[str, list[int]] = {}
    for day in WEEKDAYS:
        got = raw.get(day)
        hours = got if isinstance(got, list | tuple) else []
        out[day] = sorted({h for h in hours if isinstance(h, int) and not isinstance(h, bool) and 0 <= h <= 23})
    return out


def followup_grid(run_hours: dict) -> dict[str, list[int]]:
    """The cells Read in your browser has, else 1 to 7 AM every day."""
    return _grid_of(run_hours.get("read_browser")) or {d: list(range(1, 7)) for d in WEEKDAYS}


def convert(bind) -> int:
    """Give every settings version with `run_hours` and no Follow up grid one, and tell each owner once. Returns how many
    rows changed."""
    changed = 0
    owners: set[str] = set()
    rows = bind.execute(sa.text("SELECT id, owner, data FROM profile_versions WHERE kind = 'settings'")).fetchall()
    for row_id, owner, raw in rows:
        data = json.loads(raw) if isinstance(raw, str | bytes) else raw
        if not isinstance(data, dict) or not isinstance(data.get("run_hours"), dict) or "followup" in data["run_hours"]:
            continue
        data["run_hours"]["followup"] = followup_grid(data["run_hours"])
        bind.execute(sa.text("UPDATE profile_versions SET data = :data WHERE id = :id"),
                     {"data": json.dumps(data), "id": row_id})
        owners.add(owner)
        changed += 1
    notices = sa.table(
        "notifications", sa.column("id", sa.Uuid), sa.column("owner", sa.String), sa.column("key", sa.String),
        sa.column("kind", sa.String), sa.column("title", sa.String), sa.column("body", sa.Text),
        sa.column("level", sa.String), sa.column("created_at", sa.DateTime))
    for owner in sorted(owners):
        told = bind.execute(sa.select(sa.func.count()).select_from(notices).where(
            notices.c.owner == owner, notices.c.key == NOTICE_KEY)).scalar_one()
        if not told:
            bind.execute(sa.insert(notices).values(
                id=uuid.uuid4(), owner=owner, key=NOTICE_KEY, kind="schedule_changed", title=NOTICE_TITLE,
                body=NOTICE_BODY, level="info", created_at=datetime.now(UTC).replace(tzinfo=None)))
    return changed


def upgrade() -> None:
    convert(op.get_bind())


def downgrade() -> None:
    # Forward only.
    pass
