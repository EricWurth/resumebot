"""Figure `storage` (docs/PRD.md path 50.5): the backup and the old-bodies clear, door only. What the day recorded
(`work/day_tally.py`): `backup:seconds` / `backup:writes` / `backup:bytes` / `backup:ok` / `backup:failed` (sums),
`backup:covered` and `backup:at` (sets), `bodies:owed` (max) and `bodies:cleared` (sum), all on the day the backup
covers. Nothing recorded and no clear owed says nothing (None), never a zero. A reader's session, no turn, no write."""

from __future__ import annotations

import shutil
from datetime import timedelta

from app import settings as app_settings
from app.jobsearch.figures import Figure, register
from app.jobsearch.work import day_tally

MB = 1024 * 1024
TREND_DAYS = 7


def _mb(size: float) -> float:
    return round(size / MB, 1)


def _disk_free_gb() -> float | None:
    data = app_settings.data_dir()
    if data is None:
        return None
    try:
        return round(shutil.disk_usage(data).free / 1024 ** 3, 1)
    except OSError:
        return None


@register("storage")
async def section(session, owner, day, start, end) -> Figure | None:
    tally = await day_tally.read(session, owner, day)
    sums, maxes, sets = tally.get("sums", {}), tally.get("maxes", {}), tally.get("sets", {})
    ok, failed = int(sums.get("backup:ok", 0)), int(sums.get("backup:failed", 0))
    owed = maxes.get("bodies:owed")
    if not ok and not failed and owed is None:
        return None
    last = None
    if ok:
        writes = max(sums.get("backup:writes", 0), 1)
        last = {"at": max(sets.get("backup:at") or [None], key=lambda at: at or ""),
                "seconds": round(sums.get("backup:seconds", 0) / writes, 1),
                "mb": _mb(sums.get("backup:bytes", 0) / writes), "ok": True}
    trend = []
    for back in range(TREND_DAYS - 1, -1, -1):
        past = day - timedelta(days=back)
        part = tally if back == 0 else await day_tally.read(session, owner, past)
        made = part.get("sums", {})
        if made.get("backup:ok"):
            writes = max(made.get("backup:writes", 0), 1)
            trend.append({"day": past.isoformat(), "mb": _mb(made.get("backup:bytes", 0) / writes)})
    cleared = sums.get("bodies:cleared", 0)
    bodies = None
    if owed is not None:
        bodies = {"owed": int(owed), "eta_days": round(owed / cleared, 1) if cleared else None}
    return Figure(door={"last_backup": last, "size_trend_mb": trend,
                        "covered": f"day:{day.isoformat()}" in (sets.get("backup:covered") or []),
                        "failed_attempts": failed, "disk_free_gb": _disk_free_gb(), "bodies": bodies})
