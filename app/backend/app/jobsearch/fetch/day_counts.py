"""The traffic meter's counters, carried into the day's tally (`work/day_tally.py`) so they survive an engine restart
(docs/PRD.md 28.8c; the owner, 2026-12-02: the 2.51.0 measures). `fetch/traffic.py` counts in process memory and never
resets its cumulative counters; `note` is called every minute by the engine (`handlers.tick_minute`, and the engine's
stop) and adds what changed since the previous note to the tally of the owner's calendar day: requests, bytes, page
loads and unchanged answers as sums, the page browser's largest size as a max, the hosts reached as sets. The tally is
what `work/scorecard.py` reads, so the day's figures are the whole day whatever restarted in it.

Two limits, both small. `traffic.new_night` (called when a day's first read begins) clears the browser's peak and the
host sets, so up to a minute of hosts and peak seen before that moment can be lost (`note` runs every minute). A change
is booked to the day it is noted in: one counted across midnight lands in the new day, and since the meter's windows end
on quarter hours the error is at most a quarter hour. Reads nothing, sends nothing, never raises."""

import logging
from datetime import date, datetime

from app import db
from app.jobsearch import facts
from app.jobsearch.fetch import traffic
from app.jobsearch.work import day_tally, hours

log = logging.getLogger(__name__)

_last = [0, 0, 0, 0, 0]  # plain requests, plain bytes, unchanged, page loads, page bytes, as last noted
_started: set[date] = set()  # the days this process has begun counting (so the tally's first_at is the engine's start)
_noted_hosts: dict[date, dict[str, set[str]]] = {}  # the hosts already given to the tally, by day and way
_noted_peak: dict[date, float] = {}  # the browser's peak already given to the tally, by day
#: What earlier processes of the day had stored when this one began counting (`carry`), by day: the night's sentence
#: adds it to this process's own change (`traffic.line`).
_carried: dict[date, dict[str, float]] = {}
NAMES = ("plain_requests", "plain_bytes", "plain_unchanged", "page_loads", "page_bytes")


def reset() -> None:
    """Forget what was last noted (a test's start; a restart does it by being a new process)."""
    _last[:] = [0, 0, 0, 0, 0]
    _started.clear()
    _noted_hosts.clear()
    _noted_peak.clear()
    _carried.clear()


async def carry(owner: str, now: datetime | None = None) -> None:
    """Once for each day this process counts in, before its first `note` of the day: read what the day's tally already
    holds of the traffic (the sums an engine that ran earlier in the day flushed), so the night's sentence is the day's
    and not this process's alone (found 2026-12-08: a restart in the night had dropped the first process's downloads
    from it). A read that fails leaves the day with none carried (the sentence then says this process's alone). Never
    raises."""
    try:
        day = hours.day_of(now)
        if day in _carried:
            return
        _carried[day] = {}
        async with db.read_session_factory()() as reader:
            stored = day_tally._load(await facts.get(reader, owner, day_tally.key_of(day)))
        sums = stored.get("sums") or {}
        _carried[day] = {name: float(sums[name]) for name in NAMES if isinstance(sums.get(name), int | float)}
    except Exception:
        log.debug("day counts carry failed", exc_info=True)


def carried(now: datetime | None = None) -> dict[str, float]:
    """What earlier processes stored of the traffic for the day `now` is in (`carry`); nothing before it ran."""
    return _carried.get(hours.day_of(now), {})


def note(now: datetime | None = None) -> None:
    """Add the change of the traffic counters since the last note to the tally of the day `now` is in. Never raises."""
    try:
        day = hours.day_of(now)
        if day not in _started:
            _started.add(day)
            day_tally.add(day, "plain_requests", 0)  # the day's counting began now: stamps the tally's first_at
        now_values = [traffic._plain[0], traffic._plain[1], traffic._unchanged[0], traffic._pages[0],
                      traffic._pages[1]]
        for name, now_value, before in zip(NAMES, now_values, _last, strict=True):
            if now_value > before:
                day_tally.add(day, name, now_value - before)
        _last[:] = now_values
        if traffic._memory[0] > _noted_peak.get(day, 0):  # only a larger peak is written (a quiet minute takes no turn)
            _noted_peak[day] = traffic._memory[0]
            day_tally.top(day, "browser_peak_bytes", traffic._memory[0])
        for name, way in (("plain_hosts", "plain"), ("browser_hosts", "browser")):
            seen = _noted_hosts.setdefault(day, {}).setdefault(name, set())
            for host in sorted(traffic._sites[way] - seen):  # only a new host is written
                seen.add(host)
                day_tally.member(day, name, host)
    except Exception:  # a count that fails says nothing
        log.debug("day counts note failed", exc_info=True)
