"""Figure `claude_yield` (docs/PRD.md path 50.5, G12): what each kind of Claude session cost per unit it handed on, and
how the parser's jobs went by mode. Door only: no screen shows it.

`door` = {by_kind: {kind: {usd, units, unit, usd_per_unit}}, parser_modes: {mode: {jobs, done, failed}}}. The kinds and
their units are the day's cost row's (`CostNight.data["kinds"]`, `cost_report.UNIT_NAMES`: the Haiku rank, mail, the
coach, Find Gaps, the roles checker and the tagging each have their own); a kind that cost dollars and handed nothing
on has `usd_per_unit` None, never an invented figure. `parser_modes` counts the parse jobs created in the window by
`ParseJob.kind`: jobs, finished done, and failed. None when the day has neither a cost row's kinds nor a parse job."""

from sqlalchemy import select

from app.jobsearch.figures import Figure, register
from app.jobsearch.models import CostNight, ParseJob


def _kind(block: dict) -> dict:
    units = block.get("units")
    return {"usd": block.get("usd"), "units": units, "unit": block.get("unit"),
            "usd_per_unit": block.get("per_unit_usd") if units else None}


@register("claude_yield")
async def section(session, owner, day, start, end) -> Figure | None:
    row = (await session.execute(select(CostNight).where(CostNight.owner == owner, CostNight.night == day))).scalar()
    data = row.data if row is not None and isinstance(row.data, dict) else {}
    kinds = data.get("kinds") or {}
    jobs = (await session.execute(select(ParseJob.kind, ParseJob.state).where(
        ParseJob.owner == owner, ParseJob.created_at >= start, ParseJob.created_at < end))).all()
    if not kinds and not jobs:
        return None
    modes: dict[str, dict[str, int]] = {}
    for kind, state in jobs:
        m = modes.setdefault(kind, {"jobs": 0, "done": 0, "failed": 0})
        m["jobs"] += 1
        m["done"] += state == "done"
        m["failed"] += state == "failed"
    door: dict = {}
    if kinds:
        door["by_kind"] = {name: _kind(block) for name, block in kinds.items()}
    if modes:
        door["parser_modes"] = modes
    return Figure(door=door)
