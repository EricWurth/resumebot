"""The `cost` screen's measure parts (docs/PRD.md path 50.5; G2, G7, G12): where the day's time and Claude dollars went,
how long the Claude sessions ran, and what a Claude dollar bought. Numbers only; the screen words them. Never a page
load, byte, seconds per look or machine counter (those stay in night.summary), and never dollars for code-only work."""

from app.jobsearch import figures

PARTS = ('jobs', 'sessions', 'yield')
JOBS_SHOWN = 6
KINDS_SHOWN = 3
WAIT_MIN = 5


def _jobs(door) -> list | None:
    if not door:
        return None
    rows = []
    for name, f in (door.get("functions") or {}).items():
        minutes = round((f.get("seconds") or 0) / 60, 1)
        usd = f.get("usd")
        if minutes <= 0 and not usd:
            continue
        rows.append({"key": name, "label": name, "minutes": minutes or None, "usd": usd,
                     "units": f.get("units") or None, "unit": f.get("unit")})
    rows.sort(key=lambda r: (-(r["minutes"] or 0), -(r["usd"] or 0)))
    return rows[:JOBS_SHOWN] or None


def _sessions(door) -> dict | None:
    by_kind = (door or {}).get("by_kind") or {}
    kinds = [{"kind": k, "label": k, "minutes": v.get("minutes") or 0} for k, v in by_kind.items()]
    total = round(sum(k["minutes"] for k in kinds), 1)
    if total <= 0:
        return None
    kinds.sort(key=lambda k: -k["minutes"])
    waited = ((door.get("lanes") or {}).get("all_busy_wait_minutes")) or 0
    return {"minutes": total, "by_kind": kinds[:KINDS_SHOWN],
            "all_busy_wait_minutes": waited if waited >= WAIT_MIN else None}


def _yield(door) -> list | None:
    rows = [{"kind": k, "label": k, "usd": v.get("usd") or 0, "units": v["units"], "unit": v["unit"],
             "usd_per_unit": v["usd_per_unit"]}
            for k, v in ((door or {}).get("by_kind") or {}).items()
            if v.get("unit") and (v.get("units") or 0) >= 1 and v.get("usd_per_unit") is not None]
    return rows or None


async def build(session, owner, day, start, end) -> dict:
    doors = await figures.door_of(('by_job', 'sessions', 'claude_yield'), session, owner, day, start, end)
    return {"jobs": _jobs(doors.get('by_job')), "sessions": _sessions(doors.get('sessions')),
            "yield": _yield(doors.get('claude_yield'))}
