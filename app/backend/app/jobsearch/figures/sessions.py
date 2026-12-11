"""Figure `sessions` (docs/PRD.md path 50.5, G7; the owner, 2026-12-03): how the day's Claude sessions used the lanes.
Door only: no screen shows it.

Per kind, the minutes and dollars come from the day's cost row (`CostNight.data["kinds"]`, whose totals now hold the
session seconds the transcripts give). The rest is recorded where it happens, in the day's tally (restart-safe, flushed
by the minute tick): an ended session adds its seconds to its lane (`lane:<runner>:busy_s`, `note_end`); the time work
waited with every lane busy accumulates in `lane:all_busy_wait_s` (`note_wait`); and an hour in which the pool was held
by Claude's usage limit, the peak hours or the nightly budget is a member of `hold:<reason>` (`note_hold`, the shape of
the missions' `skip:` sets). A lane is idle for the ticked time of the day minus its busy time, for each of the owner's
active sessions. The ticked time is what has passed (a day still going counts its ticked hours up to now, never the ones
to come), for as many lanes as the owner allows or as ran that day, whichever is more: a lane's busy seconds are
recorded whatever the hour, so the busy sum is of every lane and every hour (found 2026-12-08, bug hunt 3). A day that
recorded nothing says nothing (None), never an invented zero."""

import logging
from datetime import datetime

from sqlalchemy import select

from app.jobsearch.figures import Figure, register
from app.jobsearch.models import CostNight
from app.timeutil import utc_now

log = logging.getLogger(__name__)

LANE = "lane:"
WAIT = "lane:all_busy_wait_s"
HOLD = "hold:"
#: The reasons the pool's hold is told by, in the order the door lists them.
HOLDS = ("usage", "peak", "budget")

#: Since when work has waited with every lane busy, by owner (a span still open at a restart is lost).
_waiting: dict[str, datetime] = {}


def forget() -> None:
    """Drop the open wait spans (the tests, between cases)."""
    _waiting.clear()


def note_end(owner: str, runner: str, began: datetime | None, now: datetime | None = None) -> None:
    """A session ended: add the seconds it held its lane (`runner`) to the day's tally. Nothing when its start was not
    heard (a restart between). Never raises."""
    try:
        if began is None or not runner:
            return
        from app.jobsearch.work import day_tally, hours  # late: `hours` reads the profile, which reads missions

        moment = now or utc_now()
        seconds = (moment - began).total_seconds()
        if seconds > 0:
            day_tally.add(hours.day_of(moment), f"{LANE}{runner}:busy_s", round(seconds))
    except Exception:
        log.debug("session busy note failed", exc_info=True)


def note_wait(owner: str, waiting: bool, now: datetime | None = None) -> None:
    """Work waits with every lane busy (`waiting`), or does not. The span from the first call that says it waits to the
    next that says it does not is added to the day's tally when it closes. Never raises."""
    try:
        moment = now or utc_now()
        if waiting:
            _waiting.setdefault(owner, moment)
            return
        since = _waiting.pop(owner, None)
        if since is not None and (moment - since).total_seconds() > 0:
            from app.jobsearch.work import day_tally, hours

            day_tally.add(hours.day_of(moment), WAIT, round((moment - since).total_seconds()))
    except Exception:
        log.debug("all-busy wait note failed", exc_info=True)


def note_hold(reason: str, now: datetime | None = None) -> None:
    """The pool was held for `reason` (`HOLDS`) in this hour of the clock. Any other reason adds nothing. Never
    raises."""
    try:
        if reason not in HOLDS:
            return
        from app.jobsearch.work import day_tally, hours

        moment = now or utc_now()
        day_tally.member(hours.day_of(moment), f"{HOLD}{reason}", hours.cell_start(moment).isoformat())
    except Exception:
        log.debug("pool hold note failed", exc_info=True)


def _minutes(seconds: float) -> float:
    return round(seconds / 60, 1)


@register("sessions")
async def section(session, owner, day, start, end) -> Figure | None:
    from app.jobsearch.profile import store as profile_store
    from app.jobsearch.work import day_tally, hours

    row = (await session.execute(select(CostNight).where(CostNight.owner == owner, CostNight.night == day))).scalar()
    data = row.data if row is not None and isinstance(row.data, dict) else {}
    tally = await day_tally.read(session, owner, day)
    sums, sets = tally.get("sums") or {}, tally.get("sets") or {}
    by_kind = {kind: {"minutes": _minutes(k.get("seconds") or 0.0), "sessions": k.get("sessions", 0),
                      "usd": k.get("usd", 0.0)} for kind, k in (data.get("kinds") or {}).items()}
    busy = sum(v for k, v in sums.items() if k.startswith(LANE) and k.endswith(":busy_s"))
    waited = sums.get(WAIT, 0)
    timed_out = int((data.get("total") or {}).get("asks_timed_out") or 0)
    holds = {r: len(sets[HOLD + r]) for r in HOLDS if sets.get(HOLD + r)}
    if not (by_kind or busy or waited or timed_out or holds):
        return None
    settings = (await profile_store.current(session, owner)).settings
    passed = hours.ticked_seconds(settings, hours.DAY, hours.day_start(day), min(hours.day_end(day), utc_now()))
    ran = sum(1 for k, v in sums.items() if k.startswith(LANE) and k.endswith(":busy_s") and v)
    window = passed * max(int(settings.active_sessions), ran, 1)
    return Figure(door={
        "by_kind": by_kind,
        "lanes": {"busy_minutes": _minutes(busy), "idle_minutes": _minutes(max(window - busy, 0)),
                  "all_busy_wait_minutes": _minutes(waited)},
        "checkins_timed_out": timed_out,
        "holds": holds,
    })
