"""A site is stopped for good only at its second refusal (PRD path 28; the owner, 2026-11-19: "make it two refusals. one
site doing maintenence or being down doesn't mean its broken forever. If it fails - we just need to make a new runbook").

Adds `refusals` to the browser's per-domain record: the refusals counted at the domain since its last successful read
(0, 1 or 2). The first refusal pauses the domain until the owner's next off hours start (`stopped_until`); a refusal
after that pause is the second and stops it for good (`stopped_until` None), as every stop was.

Every stop recorded for good today is treated as a first refusal: `refusals` 1 and `stopped_until` the owner's next off
hours start, so the domain is read again then, its waiting items that were ended with "is stopped" reopen (the queue's
thaw, `browser/queue.py`), and a refusal then is its second and stops it for good. Two kinds of row are left as they
are: a stop that already ends (a site whose runbook says it stops for the night, `stopped_until` set), which never
counts, and a stop recorded under the old "blocked N times in a row" rule (`stopped_for` starts with "blocked", it
met several refusals), which stays for good with `refusals` 2.

A migration reads no app code beyond the owner's time zone: the next off hours start is worked out here from the owner's
newest settings version (`off_hours_start` and `off_hours_end`, 01:00 and 07:00 unless chosen), as the app does
(`work/hours.next_off_hours_start`); a window with no start or end, or the same start and end, is a day on. Forward only.

Revision ID: 0175
Revises: 0174
"""

import json
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

import sqlalchemy as sa
from alembic import op

revision = "0175"
down_revision = "0174"
branch_labels = None
depends_on = None

OLD_RULE = "blocked %"  # "blocked N times in a row; last: ..." (the start-up repair of 2026-10-27)


def _clock(value) -> time | None:
    parts = str(value or "").strip().split(":")
    if len(parts) != 2 or not all(p.isdigit() for p in parts):
        return None
    hour, minute = int(parts[0]), int(parts[1])
    return time(hour, minute) if hour < 24 and minute < 60 else None


def next_off_hours_start(settings: dict, now: datetime, zone: ZoneInfo) -> datetime:
    """When the off-hours window next begins after `now` (UTC), counted from inside the window too."""
    start = _clock(settings.get("off_hours_start", "01:00"))
    end = _clock(settings.get("off_hours_end", "07:00"))
    if start is None or end is None or start == end:
        return now + timedelta(days=1)
    day = now.astimezone(zone).date()
    began = datetime.combine(day, start, zone).astimezone(UTC)
    if began <= now:
        began = datetime.combine(day + timedelta(days=1), start, zone).astimezone(UTC)
    return began


def _settings_of(bind, owner: str) -> dict:
    raw = bind.execute(sa.text("SELECT data FROM profile_versions WHERE owner = :o AND kind = 'settings' "
                               "ORDER BY version DESC LIMIT 1"), {"o": owner}).scalar()
    data = json.loads(raw) if isinstance(raw, (str, bytes)) else raw
    return data if isinstance(data, dict) else {}


def pause_the_stops(bind, zone: ZoneInfo, now: datetime) -> int:
    """Make every stop for good (but the old rule's) a first refusal. Returns how many rows changed."""
    changed = bind.execute(sa.text(
        "UPDATE js_browser_domains SET refusals = 2 WHERE stopped_at IS NOT NULL AND stopped_until IS NULL "
        "AND stopped_for LIKE :old"), {"old": OLD_RULE}).rowcount or 0
    rows = bind.execute(sa.text(
        "SELECT id, owner FROM js_browser_domains WHERE stopped_at IS NOT NULL AND stopped_until IS NULL "
        "AND refusals = 0")).fetchall()
    starts: dict[str, datetime] = {}
    for row_id, owner in rows:
        if owner not in starts:
            starts[owner] = next_off_hours_start(_settings_of(bind, owner), now, zone)
        bind.execute(sa.text("UPDATE js_browser_domains SET refusals = 1, stopped_until = :until WHERE id = :id"),
                     {"until": starts[owner].astimezone(UTC).replace(tzinfo=None), "id": row_id})
        changed += 1
    return changed


def upgrade() -> None:
    from app.settings import settings

    bind = op.get_bind()
    op.add_column("js_browser_domains",
                  sa.Column("refusals", sa.SmallInteger(), nullable=False, server_default="0"))
    try:
        zone = ZoneInfo(settings.timezone)
    except Exception:
        zone = ZoneInfo("UTC")
    pause_the_stops(bind, zone, datetime.now(UTC))


def downgrade() -> None:
    # Forward only.
    pass
