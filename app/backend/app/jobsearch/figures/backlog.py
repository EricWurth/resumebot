"""Figure `backlog` (docs/PRD.md path 50.5, G6): what waits in the browser queue, by kind, and how long it would take to
clear. Door only: no screen reads it.

Per kind, grouped by the mission whose grid takes the work: `followup` (the code-only part: a Followup needed role's
source, read and listing items, `takeable.follows_up`) and `read_browser` (everything else). Each kind gives what waits
now, the age of the oldest waiting item in hours, the items settled an hour (the day's attempts that came to a result,
over the ticked hours of the mission's grid that ran) and the nights to clear (what waits over what the grid settles in
a day at that rate; null while no rate is known, never a zero), and `history`: the closing backlog of each of the last
seven days. The closing backlog is a recording, not a query: the day's cover point (`work/scorecard.py`) puts each
kind's waiting count and oldest age in the day's tally (`end:wait:<mission>:<kind>`, `end:oldest_h:<mission>:<kind>`),
so a day keeps what it ended with, which `night_left`'s one overwritten fact never did."""

from collections import defaultdict
from datetime import date, datetime, timedelta

from sqlalchemy import case, func, select

from app.jobsearch.browser import takeable
from app.jobsearch.figures import Figure, register
from app.jobsearch.models import BrowserAttempt, BrowserItem
from app.jobsearch.profile import store as profile_store
from app.jobsearch.work import day_tally
from app.jobsearch.work import hours as night
from app.timeutil import aware, utc_now

#: The kinds of browser item, and the days of history each keeps.
KINDS = ("read", "source", "listing", "scan", "map", "record")
HISTORY_DAYS = 7
HOUR = 3600.0


def wait_key(group: str, kind: str) -> str:
    return f"end:wait:{group}:{kind}"


def oldest_key(group: str, kind: str) -> str:
    return f"end:oldest_h:{group}:{kind}"


def _group(code_only_follows: bool) -> str:
    return takeable.FOLLOW_MISSION if code_only_follows else takeable.MISSION


#: The kinds the code-only slice (Follow up's grid) holds: a Followup needed role's chase.
FOLLOW_KINDS = ("read", "source", "listing")


def covered() -> list[tuple[str, str]]:
    """Each (mission, kind) the closing backlog is recorded for, even when nothing waits (a zero is a day that ended
    empty, not a day that said nothing)."""
    return [*((takeable.FOLLOW_MISSION, kind) for kind in FOLLOW_KINDS),
            *((takeable.MISSION, kind) for kind in KINDS)]


async def waiting_now(session, owner: str, now: datetime) -> dict[tuple[str, str], tuple[int, float]]:
    """What waits now, by (mission, kind): how many, and the oldest one's age in hours. Items a session holds or that
    are done are not waiting; one only the app's code takes is, as the queue counts it for its own grid."""
    follows = takeable.follow_items()
    rows = (await session.execute(
        select(BrowserItem.kind, case((follows, 1), else_=0), func.count(BrowserItem.id),
               func.min(BrowserItem.created_at)).where(
            BrowserItem.owner == owner, BrowserItem.state == "waiting").group_by(
            BrowserItem.kind, case((follows, 1), else_=0)))).all()
    out: dict[tuple[str, str], tuple[int, float]] = {}
    for kind, follow, n, oldest in rows:
        made = aware(oldest) if oldest is not None else None
        age = max(0.0, (now - made).total_seconds() / HOUR) if made is not None else 0.0
        out[(_group(bool(follow)), kind)] = (int(n), round(age, 1))
    return out


async def _settled(session, owner: str, start: datetime, end: datetime) -> dict[tuple[str, str], int]:
    """The day's attempts that came to a result (a try that ran out with none is not one), by (mission, kind), the
    mission being the grid the item waits for."""
    follows = takeable.follow_items()
    rows = (await session.execute(
        select(BrowserAttempt.kind, case((follows, 1), else_=0), func.count(BrowserAttempt.id)).join(
            BrowserItem, BrowserItem.id == BrowserAttempt.item_id).where(
            BrowserAttempt.owner == owner, BrowserAttempt.at >= start, BrowserAttempt.at < end,
            BrowserAttempt.outcome != "no_result").group_by(
            BrowserAttempt.kind, case((follows, 1), else_=0)))).all()
    return {(_group(bool(follow)), kind): int(n) for kind, follow, n in rows}


@register("backlog")
async def section(session, owner, day: date, start: datetime, end: datetime) -> Figure | None:
    now = utc_now()
    settings = (await profile_store.current(session, owner)).settings
    waiting = await waiting_now(session, owner, now)
    settled = await _settled(session, owner, start, end)
    tallies = {}
    for back in range(HISTORY_DAYS - 1, -1, -1):
        d = day - timedelta(days=back)
        tallies[d] = (await day_tally.read(session, owner, d))["sums"]
    kept: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for d, sums in tallies.items():
        for name, value in sums.items():
            parts = name.split(":")
            if len(parts) == 4 and parts[:2] == ["end", "wait"]:
                kept[(parts[2], parts[3])].append({"day": d.isoformat(), "end_waiting": int(value)})
    keys = sorted(set(waiting) | set(settled) | set(kept),
                  key=lambda k: (k[0] != takeable.FOLLOW_MISSION, KINDS.index(k[1]) if k[1] in KINDS else 99))
    if not keys:
        return None
    ran_to = min(end, max(start, now))
    by_kind: dict[str, dict] = {}
    for group, kind in keys:
        grid_hours = night.ticked_seconds(settings, group, start, ran_to) / HOUR
        full_day = night.ticked_in_day(settings, group, day) / HOUR
        count = settled.get((group, kind), 0)
        per_hour = count / grid_hours if count and grid_hours else None
        n, oldest = waiting.get((group, kind), (0, None))
        nights = n / (per_hour * full_day) if per_hour and full_day else None
        by_kind.setdefault(group, {})[kind] = {
            "waiting_now": n, "oldest_hours": oldest if n else None,
            "settled_per_hour": None if per_hour is None else round(per_hour, 1),
            "nights_to_clear": None if nights is None else round(nights, 1),
            "history": kept.get((group, kind), [])}
    return Figure(door={"by_kind": by_kind})
