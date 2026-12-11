"""The measure lines of the owner's screens (docs/PRD.md path 50.5): one builder per screen, each answering the parts
its screen shows as plain numbers (the frontend words them). A part the day recorded nothing for is None, and the line
is left out, never a zero. A part that is None today is taken from the last finished night. Reads only, on a reader."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from app.jobsearch.figures.lines import cost, launch, limits, pipeline, profile, where
from app.jobsearch.pool import cost_report
from app.jobsearch.work import hours

Builder = Callable[..., Awaitable[dict]]
SCREENS: dict[str, Builder] = {
    "cost": cost.build, "limits": limits.build, "where": where.build,
    "pipeline": pipeline.build, "launch": launch.build, "profile": profile.build,
}
PARTS: dict[str, tuple[str, ...]] = {
    "cost": cost.PARTS, "limits": limits.PARTS, "where": where.PARTS,
    "pipeline": pipeline.PARTS, "launch": launch.PARTS, "profile": profile.PARTS,
}


async def read(session, owner: str, screen: str) -> dict | None:
    """The answer for `screen`, `{screen, day, ...parts}`, or None for a screen that is not one."""
    builder = SCREENS.get(screen)
    if builder is None:
        return None
    day = hours.day_of()
    start, end = cost_report.window(day)
    got = await builder(session, owner, day, start, end)
    parts = {name: got.get(name) for name in PARTS.get(screen, tuple(got))}
    if any(v is None for v in parts.values()):
        earlier = cost_report.last_finished_night(await cost_report.settings_for(session, owner))
        if earlier != day:
            s2, e2 = cost_report.window(earlier)
            before = await builder(session, owner, earlier, s2, e2)
            parts = {k: (v if v is not None else before.get(k)) for k, v in parts.items()}
    return {"screen": screen, "day": day.isoformat(), **parts}
