"""Figure `silent`: the housekeeping and background tasks that fix or drop things without saying so, one count a day
by kind (the owner, 2026-12-03; docs/PRD.md path 50.5). Each place that fixed something adds its number to the day's
tally under `silent:<kind>` (`note`); the section reads the sums. Door only: nothing here is a screen's. A day with
nothing fixed says nothing (None), never an invented zero."""

import logging

from app.jobsearch.figures import Figure, register

log = logging.getLogger(__name__)

PREFIX = "silent:"
#: What is counted, in the order the door lists it. A kind with nothing to count is absent from the answer.
KINDS = ("stuck_runs_closed", "jobs_failed_late", "leases_expired", "claims_lapsed", "searches_resumed",
         "todos_dropped", "board_sweeps", "own_lookups", "wake_retries", "planner_retries", "first_reads")


def note(kind: str, amount: int | float = 1) -> None:
    """Add what a silent part fixed to the day's tally. Adds nothing for nothing (zero or less). Never raises: the part
    it sits in does what it did before."""
    try:
        if amount <= 0:
            return
        from app.jobsearch.work import day_tally, hours  # late: `hours` reads the profile, which reads missions

        day_tally.add(hours.day_of(), f"{PREFIX}{kind}", amount)
    except Exception:
        log.debug("silent work note failed", exc_info=True)


@register("silent")
async def section(session, owner, day, start, end) -> Figure | None:
    from app.jobsearch.work import day_tally

    sums = (await day_tally.read(session, owner, day)).get("sums") or {}
    by_kind = {kind: int(sums[PREFIX + kind]) for kind in KINDS if sums.get(PREFIX + kind, 0) > 0}
    if not by_kind:
        return None
    return Figure(door={"by_kind": by_kind, "total": sum(by_kind.values())})
