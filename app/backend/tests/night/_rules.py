"""The owner's numbers, restated, for the night checker. Independent in logic, shared in constants: the logic below is
written again here, on purpose, so a bug in the app's own copy cannot hide itself; a number is taken from the app only
where the app names it (`hand_outs.MAX_CLAIMS`, `db.HOLD_WARN_SECONDS`, the pure functions of `data_rules`). A ruling
that changes edits the code, its unit tests and the one rules function that cites it, together.

`data_rules.SLACK` (15 minutes, late for a sweep) is for how late a sweep may be and is never a lease's slack here.

No import of the app's own grid (`work/hours.py`): the grid below is a dict from weekday (0 Monday) to its ticked
hours."""

from collections import defaultdict
from collections.abc import Callable, Iterator
from dataclasses import dataclass

from app.db import HOLD_WARN_SECONDS  # noqa: F401 (re-exported: the one write-turn constant)
from app.jobsearch.work.hand_outs import MAX_CLAIMS  # noqa: F401 (re-exported: the one hand-over constant)

from . import Trace, Violation
from ._ledger import OK, REFUSAL, Row

#: One rule over a night's trace: the `Violation`s it finds.
Invariant = Callable[[Trace], list[Violation]]

HOUR = 3600.0
DAY = 24 * HOUR
WEEK = 7 * DAY

Grid = dict[int, frozenset[int]]


def ticked(grid: Grid, t: float) -> bool:
    """Whether second `t` falls in a ticked hour. CLAUDE.md, "When it runs is a grid for each scheduled mission" (the
    owner, 2026-11-28): a block is an hour, and nothing scheduled runs outside a ticked one."""
    t = t % WEEK
    return int(t // HOUR) % 24 in grid.get(int(t // DAY), frozenset())


def next_ticked(grid: Grid, t: float) -> float:
    """The first instant at or after `t` in a ticked hour: `t` itself when it is in one, else the next ticked hour's
    start. CLAUDE.md, "Pauses by the clock" (2026-11-28): the instant, not an hour's start. A grid with no tick answers
    infinity."""
    if ticked(grid, t):
        return t
    start = (t // HOUR + 1) * HOUR
    for _ in range(7 * 24):
        if ticked(grid, start):
            return start
        start += HOUR
    return float("inf")


def pause_end(grid: Grid, refused_at: float, added: bool) -> float:
    """When the pause after a first refusal ends: the refusal plus 24 hours (48 for a site the user added), then the
    first ticked hour. CLAUDE.md, the two-refusal rule (the owner, 2026-11-19, 2026-11-24 and 2026-11-28)."""
    return next_ticked(grid, refused_at + (48 if added else 24) * HOUR)


#: CLAUDE.md, "The natural pace is the default for every site" (the owner, 2026-11-20): 45 to 150 seconds between two
#: pages of a domain, a break of 3 to 8 minutes after every 4 to 7 pages.
PAGE_GAP_MIN, PAGE_GAP_MAX = 45.0, 150.0
BREAK_MIN, BREAK_MAX = 180.0, 480.0
MOST_PAGES_BETWEEN_BREAKS = 7
#: Changing from one employer's board to the next on a job system's host (the owner, 2026-11-27: "as long as we aren't
#: trying to grab an entire site in a few seconds, its fine."): a third of the shortest page gap.
BOARD_GAP_MIN = PAGE_GAP_MIN / 3


def page_gap_floor(same_board: bool) -> float:
    """The least seconds between two page loads on one domain: 45, or a third of that when the board changes."""
    return PAGE_GAP_MIN if same_board else BOARD_GAP_MIN


def is_break(gap: float) -> bool:
    """Whether a gap between two pages is a break (3 minutes or more)."""
    return gap >= BREAK_MIN


#: The plain floor per host when a scenario names none: about one request a second (CLAUDE.md, the polite fetcher).
DEFAULT_PACE = 1.0


def plain_floor(pace: dict[str, float], key: str) -> float:
    """The least seconds between two requests on a host or job system, whichever path made them (the owner,
    2026-11-24: no gap is shorter than the pace; a site's own slower pace is never undercut)."""
    return pace.get(key, DEFAULT_PACE)


def requests(trace: Trace) -> list[Row]:
    """Every request of the night (a database write is none), in time order."""
    return sorted((r for r in trace.rows if r.via != "db"), key=lambda r: r.t)


def by_scope(rows: list[Row]) -> dict[str, list[Row]]:
    """The rows grouped by their scope (a host, or a board id on a host shared by many employers), in order."""
    out: dict[str, list[Row]] = defaultdict(list)
    for r in rows:
        out[r.scope].append(r)
    return out


@dataclass(frozen=True)
class LadderStep:
    """One request seen by the two-refusal ladder. `stopped`, `in_pause` and `paused_until` are the state it met;
    `stopped_after` and `paused_until_after` are the state it left."""

    scope: str
    row: Row
    stopped: bool
    in_pause: bool
    paused_until: float | None
    stopped_after: bool
    paused_until_after: float | None


def ladder_walk(trace: Trace) -> Iterator[LadderStep]:
    """The two-refusal ladder, walked per scope in time order: the first refusal pauses the scope to `pause_end`; a
    refusal after the pause is the second and stops it for good; a success forgets the first; a request after a stop
    changes nothing, and nor does anything that counts toward nothing (the owner, 2026-11-19: "make it two
    refusals")."""
    for scope, rows in by_scope(requests(trace)).items():
        added = scope in trace.scenario.added
        paused_until: float | None = None
        stopped = refused_once = False
        for r in rows:
            in_pause = not stopped and paused_until is not None and r.t < paused_until
            before = (stopped, paused_until)
            if not stopped:
                if r.status == REFUSAL:
                    if refused_once and not in_pause:
                        stopped = True
                    elif not refused_once:
                        refused_once = True
                        paused_until = pause_end(trace.scenario.grid, r.t, added)
                elif r.status == OK:
                    refused_once, paused_until = False, None
            yield LadderStep(scope, r, before[0], in_pause, before[1], stopped, paused_until)
