"""Figure `by_job` (docs/PRD.md path 50.5, G2): the day's functions block, one entry per function that was used: Claude
dollars (only for a function a Claude session worked for; a code-only function has `usd` None, never dollars), worker
seconds, page loads, kilobytes moved, the units it handed on and the cost or time of one, plus the day's system peaks
and per-job head. It reads the day's cost row (`CostNight.data`: `functions`, `system`, `head`), which is worked out
again once at the day's end and then marked `final` (`cost_report.note_final`); `final` false says the row is the
first build and may miss what settled after it. Door only: no screen shows it. None when the day has no cost row."""

from sqlalchemy import select

from app.jobsearch.figures import Figure, register
from app.jobsearch.models import CostNight


def _function(block: dict) -> dict:
    b, s = block.get("bandwidth") or {}, block.get("seconds") or {}
    claude = bool(block.get("usd") or block.get("sessions"))
    units, seconds = block.get("units"), s.get("w") or 0.0
    usd = block.get("usd") if claude else None
    return {
        "usd": usd, "seconds": seconds, "loads": b.get("loads", 0),
        "bytes_kb": round((b.get("kb_down") or 0) + (b.get("kb_up") or 0), 1), "units": units,
        "unit": block.get("unit"),
        "per_unit": {"usd": round(usd / units, 4) if usd is not None and units else None,
                     "seconds": round(seconds / units, 2) if units and seconds else None},
    }


@register("by_job")
async def section(session, owner, day, start, end) -> Figure | None:
    row = (await session.execute(select(CostNight).where(CostNight.owner == owner, CostNight.night == day))).scalar()
    data = row.data if row is not None and isinstance(row.data, dict) else {}
    blocks = data.get("functions")
    if not blocks:
        return None
    return Figure(door={
        "functions": {name: _function(block) for name, block in blocks.items()},
        "system": data.get("system"), "head": data.get("head"), "final": bool(data.get("final")),
    })
