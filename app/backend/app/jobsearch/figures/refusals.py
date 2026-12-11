"""Figure `refusals` (g13): what honouring the rules cost the day (docs/PRD.md path 50.5). Door only.

`door` = {refusals: {path: {kind: n}}, stopped_new: [host keys], lifted: [host keys], waiting_reads: n,
waiting_by_group: {group: n}, robots_unread: n}. The refusals, the stops set and lifted and the boards left unread by
robots.txt are the day's tally, booked where each happened (`host_stops`, `robots_kept`: sums `refuse:<path>:<kind>`
with path plain or page and kind 401, 403, 429, bot_check, soft_limit or robots; sets `stop:set` and `stop:lift`; sum
`robots:left_unread`). The reads waiting behind a stop are counted now from the browser queue's waiting items, against
the stops in force (`host_stops.stops_in_force`), and only for a day that is today. A host stopped and then lifted on
the day is listed under `lifted` alone. None when the day recorded nothing and nothing waits behind a stop."""

from collections import Counter
from datetime import datetime

from sqlalchemy import select

from app.jobsearch.fetch import groups, host_stops
from app.jobsearch.figures import Figure, register
from app.jobsearch.models import BrowserItem
from app.jobsearch.work import day_tally
from app.timeutil import utc_now

PREFIX = "refuse:"


def _refusals(sums: dict) -> dict[str, dict[str, int]]:
    out: dict[str, dict[str, int]] = {}
    for name, amount in sorted(sums.items()):
        if not name.startswith(PREFIX) or not amount:
            continue
        path, _, kind = name[len(PREFIX):].partition(":")
        out.setdefault(path, {})[kind] = int(amount)
    return out


async def _waiting(session, owner: str, now: datetime) -> dict[str, int]:
    """Waiting browser items held by a stop in force now, by read group (a job system's, else the host's own)."""
    from app.jobsearch.browser import pace as browser_pace

    stops = await host_stops.stops_in_force(session, owner, now)
    if not stops:
        return {}
    rows = (await session.execute(select(BrowserItem.link, BrowserItem.domain).where(
        BrowserItem.owner == owner, BrowserItem.state == browser_pace.WAITING))).all()
    held: Counter[str] = Counter()
    for link, domain in rows:
        if host_stops.stop_of(link or host_stops.host_of_key(domain), stops) is not None:
            held[groups.group_of_host(host_stops.host_of_key(host_stops.key_for(link, domain)))] += 1
    return dict(sorted(held.items()))


@register("refusals")
async def section(session, owner, day, start, end) -> Figure | None:
    tally = await day_tally.read(session, owner, day)
    sums, sets = tally["sums"], tally["sets"]
    now = utc_now()
    waiting = await _waiting(session, owner, now) if start <= now < end else {}
    refusals = _refusals(sums)
    lifted = sorted(sets.get("stop:lift") or [])
    stopped = sorted(set(sets.get("stop:set") or []) - set(lifted))
    unread = int(sums.get("robots:left_unread") or 0)
    if not (refusals or lifted or stopped or unread or waiting):
        return None
    return Figure(door={"refusals": refusals, "stopped_new": stopped, "lifted": lifted,
                        "waiting_reads": sum(waiting.values()), "waiting_by_group": waiting,
                        "robots_unread": unread})
