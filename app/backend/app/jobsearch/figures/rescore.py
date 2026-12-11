"""Figure `rescore` (docs/PRD.md path 50.5, measure G11): what a re-check of the roles did after a profile edit or a
release: how many roles it checked, how many changed stage, how long it took and how many waited at its start.

**The recording** is made by the re-gate (`gating/regate.py`, the pass that moves roles and writes `StageMove` rows),
at the two places the event happens. `begin` puts an engine fact `rescore:<version>:<start>` with the start time and
the trigger; `end` adds the end time and the roles checked, counts the stage changes written between the two (a role
found new, `from_status` empty, is not a change of stage; a move another part of the app makes in the same minutes is
counted too, since a move carries no pass), adds the day's tally (`rescore:roles`, `rescore:moved`, `rescore:seconds`)
and says it once in Activity. A pass cut by an engine stop never reaches `end`, so its fact stays open: the door shows
it as unfinished and nothing counts it. Nothing here changes which roles are checked or how."""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta

from sqlalchemy import func, select

from app.jobsearch import facts
from app.jobsearch.figures import Figure, register
from app.jobsearch.models import StageMove
from app.jobsearch.work import day_tally, hours
from app.timeutil import utc_now
from app.trail import service as trail

EVENT = "rescore_done"
PREFIX = "rescore:"
#: What the cause of a pass says about how it began, in the words the pass is asked with (`regate.run`'s `cause`).
_AFTER = {"profile edit": "after your profile edit", "release": "after the release", "owner": "when asked"}


def trigger_of(cause: str) -> str:
    """How a pass began, from the cause it was asked with: a saved or restored Hard pass is a profile edit, the
    re-check of stops judged under an older one is what a release leaves, anything else was asked for."""
    if cause.startswith("Hard pass version") and not cause.endswith("was loaded"):
        return "profile edit"
    if cause.startswith("Some stops were judged under an older Hard pass"):
        return "release"
    return "owner"


def day_of(at: datetime) -> date:
    return hours.day_of(at)


def _key(version: object, started: datetime) -> str:
    return f"{PREFIX}{version}:{int(started.timestamp())}"


async def begin(session, owner: str, *, version: object, trigger: str) -> str:
    """Open a pass: its fact, with the time it started. Returns the fact's key. Flushes; the caller commits."""
    started = utc_now()
    key = _key(version, started)
    await facts.put(session, owner, key, json.dumps(
        {"started_at": started.isoformat(), "trigger": trigger, "ended_at": None, "roles_rescored": None,
         "backlog": None}), now=started)
    return key


async def _moved(session, owner: str, started: datetime, ended: datetime) -> dict[str, int]:
    rows = (await session.execute(
        select(StageMove.from_status, StageMove.to_status, func.count())
        .where(StageMove.owner == owner, StageMove.at >= started, StageMove.at <= ended,
               StageMove.from_status.is_not(None))
        .group_by(StageMove.from_status, StageMove.to_status))).all()
    return {f"{was}->{now}": n for was, now, n in sorted(rows) if was != now}


def _minutes(seconds: float) -> str:
    return "under a minute" if seconds < 60 else f"{round(seconds / 60)} minutes"


async def end(session, owner: str, key: str, *, roles: int, backlog: int) -> None:
    """Close a pass: add its end time and the roles it checked, count the stage changes between the two, add the day's
    tally and say it once in Activity. Flushes; the caller commits."""
    stored = json.loads(await facts.get(session, owner, key) or "{}")
    if not stored:
        return
    started = datetime.fromisoformat(stored["started_at"])
    ended = utc_now()
    moved = await _moved(session, owner, started, ended)
    total = sum(moved.values())
    seconds = max(0.0, (ended - started).total_seconds())
    await facts.put(session, owner, key, json.dumps({**stored, "ended_at": ended.isoformat(), "roles_rescored": roles,
                                            "backlog": backlog}),
                    now=ended)
    day = day_of(started)
    day_tally.add(day, "rescore:roles", roles)
    day_tally.add(day, "rescore:moved", total)
    day_tally.add(day, "rescore:seconds", round(seconds))
    after = _AFTER.get(stored.get("trigger"), "")
    await trail.record(
        session, owner, event=EVENT, actor="app", who=trail.APP_WHO,
        sentence=f"Re-scored {roles:,} role{'' if roles == 1 else 's'} {after}: {total:,} moved stage, "
                 f"{_minutes(seconds)}.")


@register("rescore")
async def section(session, owner, day, start, end) -> Figure | None:
    """The passes that started in the window: how each began, the roles it checked, the stage changes by from->to, the
    minutes it took and how many roles waited at its start (`backlog`, the roles it had to
    check). A pass still open (cut by a stop of the engine) is
    listed with `finished` false and counts for nothing."""
    passes = []
    for text in (await facts.get_many(session, owner, PREFIX)).values():
        try:
            one = json.loads(text)
            started = datetime.fromisoformat(one["started_at"])
        except (ValueError, KeyError, TypeError):
            continue
        if not start <= started < end:
            continue
        ended = datetime.fromisoformat(one["ended_at"]) if one.get("ended_at") else None
        passes.append({
            "trigger": one.get("trigger"), "started_at": one["started_at"], "finished": ended is not None,
            "roles": one.get("roles_rescored") if ended else None,
            "moved": await _moved(session, owner, started, ended) if ended else {},
            "minutes": round((ended - started) / timedelta(minutes=1), 1) if ended else None,
            "backlog_peak": one.get("backlog")})
    if not passes:
        return None
    passes.sort(key=lambda p: p["started_at"])
    return Figure(door={"passes": passes})
