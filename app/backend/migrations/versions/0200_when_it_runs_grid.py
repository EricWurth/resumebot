"""Each install's "When it runs" grids are made from the hours it runs today (the owner, 2026-11-28, 2026-11-29).

Every scheduled mission now has a 7 x 24 grid of ticked hours of its own (`Settings.run_hours`, mission key to weekday
name to the hours ticked), replacing the one off-hours window (`off_hours_start`, `off_hours_end`) and the days to
search (`search_days`). Every saved settings version (`profile_versions`, kind `settings`) that holds no
`run_hours` gets them:

- the boards, the scout and the browser queue (`read_boards`, `scout_boards`, `read_browser`): exactly the hours
  searching runs today. Each day in `search_days` is a night, and a night that starts before noon (the 1 AM default)
  belongs to the evening before it, so Friday's night is the hours of Saturday morning; one that starts at noon or later
  is that day's. An hour is in when its start is inside the window; a window with the same start and end is every hour
  of each day chosen; no day chosen is a grid with nothing ticked. A version with neither field gets the defaults, 1 to
  7 AM (hours 1 to 6) on all seven days. A peak hour stays ticked: the mask is applied when the work runs.
- research and analysis (`research_employers`, `analyse_finds`): every hour of every day, as they run today.
- the mail (`read_mail`): 5 AM and 5 PM every day, its daily run times (05:30 and 17:30) as whole hours.
- the apply tabs (`open_apply_tabs`): nothing ticked (the owner, 2026-11-28: "That doesn't happen. We turned that off.
  We should give the option to schedule it.").

Each owner that had a settings version is told once, in a notification, that the mail, the reading and the packets now
follow their grids and what each was given. The old fields are left in the version (the callers that read them move in
the same release). A version that already holds `run_hours` is never changed, so a second run changes nothing. Plain
SQL and JSON, no app code. Forward only.

Revision ID: 0200
Revises: 0199
"""

import json
import re
import uuid
from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op

revision = "0200"
down_revision = "0199"
branch_labels = None
depends_on = None

WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
SEARCHING = ("read_boards", "scout_boards", "read_browser")
NOTICE_KEY = "when-it-runs-grids"
NOTICE_TITLE = "Each mission now has its own schedule"
NOTICE_BODY = (
    "Search Settings has a Schedule tab: one grid of hours for each mission. Reading the boards, the scout and the "
    "browser queue kept the hours they ran in before. The mail runs at 5 AM and 5 PM, research and analysis run every "
    "hour, and opening your apply tabs is off until you tick a cell. The mail, the research and the packets used to "
    "run at any hour; now nothing the schedule starts runs outside its ticked hours. What you start yourself still "
    "runs any time.")
_CLOCK = re.compile(r"([01]?\d|2[0-3]):([0-5]\d)")


def _minutes(clock: object, default: int) -> int:
    m = _CLOCK.fullmatch(str(clock or "").strip())
    return int(m.group(1)) * 60 + int(m.group(2)) if m else default


def _grid(hours_by_day: dict[int, set[int]]) -> dict[str, list[int]]:
    return {name: sorted(hours_by_day.get(i, set())) for i, name in enumerate(WEEKDAYS)}


def searching_grid(start: object, end: object, days: object) -> dict[str, list[int]]:
    """The cells the searching missions run in under the old window and days: see the module's text."""
    first, last = _minutes(start, 60), _minutes(end, 420)
    if not isinstance(days, list | tuple):
        chosen = set(range(7))
    else:
        named = {str(d).strip().lower()[:3] for d in days}
        chosen = {i for i, name in enumerate(WEEKDAYS) if name in named}
    cells: dict[int, set[int]] = {}
    for day in chosen:
        if first == last:
            cells.setdefault(day, set()).update(range(24))
            continue
        base = (day + 1) % 7 if first < 12 * 60 else day
        if first < last:
            hours = {h for h in range(24) if first <= h * 60 < last}
            cells.setdefault(base, set()).update(hours)
        else:  # the window runs on past midnight
            cells.setdefault(base, set()).update(h for h in range(24) if h * 60 >= first)
            cells.setdefault((base + 1) % 7, set()).update(h for h in range(24) if h * 60 < last)
    return _grid(cells)


def run_hours_for(data: dict) -> dict[str, dict[str, list[int]]]:
    every = {i: set(range(24)) for i in range(7)}
    mail = {i: {5, 17} for i in range(7)}
    searching = searching_grid(data.get("off_hours_start", "01:00"), data.get("off_hours_end", "07:00"),
                               data.get("search_days"))
    out = {key: json.loads(json.dumps(searching)) for key in SEARCHING}
    out["research_employers"] = _grid(every)
    out["analyse_finds"] = _grid(every)
    out["read_mail"] = _grid(mail)
    out["open_apply_tabs"] = _grid({})
    return out


def convert(bind) -> int:
    """Give every settings version without `run_hours` its grids, and tell each owner once. Returns how many rows
    changed."""
    changed = 0
    owners: set[str] = set()
    rows = bind.execute(sa.text("SELECT id, owner, data FROM profile_versions WHERE kind = 'settings'")).fetchall()
    for row_id, owner, raw in rows:
        data = json.loads(raw) if isinstance(raw, (str, bytes)) else raw
        if not isinstance(data, dict) or "run_hours" in data:
            continue
        data["run_hours"] = run_hours_for(data)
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
