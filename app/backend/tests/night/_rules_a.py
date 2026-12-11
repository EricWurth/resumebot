"""Helpers for the scenario lane A's invariants (`_invariants_a.py`): the owner's numbers about pauses, rests and the
day's end, written again from the rules and never read from the app. Pure functions over a grid (weekday, 0 Monday, to
its ticked hours) and seconds from a Monday 00:00 in the owner's zone; `_rules.py` has the shared ones (`ticked`,
`next_ticked`, `pause_end`) and is not edited here.

`NightA` is the scenario lane A's own scenario: a `Scenario` with the expectations only these invariants read, so a
night another lane plays is never held to them by accident."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from . import Scenario, Trace, _rules
from ._ledger import Row

HOUR, DAY = _rules.HOUR, _rules.DAY
#: What a rest is, in seconds, before the next ticked hour (CLAUDE.md: "24 hours, then the first ticked hour of the
#: grid", the owner, 2026-11-28).
REST = DAY


@dataclass(frozen=True)
class NightA(Scenario):
    """`lane_a` switches the lane's own invariants on. `pauses` are the spans (seconds from the start, from and to) in
    which the owner has paused search activity, and `owner_runs` the instants he asks for a run (Run now) of the board
    read; both are played by the scenario's hook, and the invariants read them from here."""

    lane_a: bool = True
    pauses: tuple[tuple[float, float], ...] = ()
    owner_runs: tuple[float, ...] = ()


def lane_a(trace: Trace) -> bool:
    return bool(getattr(trace.scenario, "lane_a", False))


def pauses_of(trace: Trace) -> tuple[tuple[float, float], ...]:
    return tuple(getattr(trace.scenario, "pauses", ()))


def system_of(trace: Trace, scope: str) -> str:
    """The job system (or host) whose rest a scope shares."""
    return trace.scenario.group_of.get(scope, scope)


def rest_end(grid: dict[int, frozenset[int]], at: float) -> float:
    """When a rest that began at `at` ends: a day on, then the first ticked instant."""
    return _rules.next_ticked(grid, at + REST)


def by_owner(row: Row) -> bool:
    return row.actor_id.startswith("owner")


def last_block_end(grid: dict[int, frozenset[int]], day: int) -> float | None:
    """The end (seconds from the start) of the calendar day's last ticked block: one hour after its last ticked hour,
    which is the next midnight when that hour is the day's last (CLAUDE.md, the backup: "even when that is midnight").
    None for a day with no tick."""
    hours = grid.get(day % 7, frozenset())
    return None if not hours else day * DAY + (max(hours) + 1) * HOUR


def block_end(grid: dict[int, frozenset[int]], at: float) -> float | None:
    """The end of the block of ticked hours that holds `at`: the start of the first hour after it that is not ticked.
    None when `at` is in no ticked hour."""
    if not _rules.ticked(grid, at):
        return None
    end = (at // HOUR + 1) * HOUR
    while _rules.ticked(grid, end) and end - at < 7 * DAY:
        end += HOUR
    return end


def local_ticked(grid: dict[int, frozenset[int]], zone: str, instant: datetime) -> bool:
    """Whether an instant falls in a ticked hour of the owner's clock in `zone`: its weekday and its hour on the wall
    clock there. The hour that spring forward skips has no cell, and the repeated hour of fall back is two cells, each
    ticked when its wall hour is."""
    local = instant.astimezone(ZoneInfo(zone))
    return local.hour in grid.get(local.weekday(), frozenset())


def hourly(start: datetime, hours: int):
    """The instants of each hour from `start`, for `hours` hours (UTC, so each is one real hour apart)."""
    return (start + timedelta(hours=n) for n in range(hours))
