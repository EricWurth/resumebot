"""Each install's map window is seeded from its own off hours (the owner, 2026-11-22).

The maps the app queues itself (a careers page it found) are handed to Claude sessions only inside one daily window:
`map_window_start`, a time of day, and `map_window_hours`, its length. A new install starts the window one hour before
its off hours begin and two hours long. Every saved settings version (`profile_versions`, kind `settings`) that holds no
`map_window_start` gets the same, counted from the `off_hours_start` that version holds (01:00 when it holds none), so no
one's hours are written here: each install's window follows its own. A value already saved is never changed. A second
run changes nothing. Plain SQL and JSON, no app code. Forward only.

Revision ID: 0183
Revises: 0182
"""

import json
import re

import sqlalchemy as sa
from alembic import op

revision = "0183"
down_revision = "0182"
branch_labels = None
depends_on = None

HOURS = 2
_CLOCK = re.compile(r"([01]?\d|2[0-3]):([0-5]\d)")


def hour_before(clock: object) -> str:
    """The time of day an hour before `clock` ("HH:MM"), midnight wrapping; 00:00 when it is no time of day."""
    m = _CLOCK.fullmatch(str(clock or "").strip())
    if not m:
        return "00:00"
    return f"{(int(m.group(1)) - 1) % 24:02d}:{m.group(2)}"


def seed(bind) -> int:
    """Add the window to every settings version without one. Returns how many rows changed."""
    changed = 0
    rows = bind.execute(sa.text("SELECT id, data FROM profile_versions WHERE kind = 'settings'")).fetchall()
    for row_id, raw in rows:
        data = json.loads(raw) if isinstance(raw, (str, bytes)) else raw
        if not isinstance(data, dict) or "map_window_start" in data:
            continue
        data["map_window_start"] = hour_before(data.get("off_hours_start", "01:00"))
        data.setdefault("map_window_hours", HOURS)
        bind.execute(sa.text("UPDATE profile_versions SET data = :data WHERE id = :id"),
                     {"data": json.dumps(data), "id": row_id})
        changed += 1
    return changed


def upgrade() -> None:
    seed(op.get_bind())


def downgrade() -> None:
    # Forward only.
    pass
