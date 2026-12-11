"""Figure `writers` (docs/PRD.md 10.7, 50.5a; the owner, 2026-12-05): the Plan-Do-Check-Act read of the packet writers,
each variant's packets, first-try rate, fix rounds, cents, minutes, redo rate and outcomes. It is the whole record so
far, not the day's, and the door part is `writers.check`'s answer. Door only. No packets says nothing."""

from app.jobsearch.figures import Figure, register
from app.jobsearch.owner_actions import writers_check


@register("writers")
async def section(session, owner, day, start, end) -> Figure | None:
    got = await writers_check.check(session, owner)
    return Figure(door=got) if got["variants"] else None
