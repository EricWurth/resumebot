"""The measuring windows of debug mode (performance round 1, lane 1A; the owner, 2026-12-10, "Yes, run it").

Three kinds of figure are summed over the engine's and the page's quarter-hour windows and written as one night line
each, only in debug mode (`night_log.emit_debug`) and never on a screen:

- `gate.late` (S7): how late a read began after it was allowed to. For the site lease (`fetch/groups.site_turn`) it is
  the seconds between the lease being handed to a waiter and the waiter running again; for the write turn it is the
  seconds a writer waited for the file's one turn (`db.turn_ends`, the same wait `turn_log` writes one by one). If these
  are a few seconds against a 45 to 150 second pace gap, more CPU would buy a cooler machine, not more reads.
- the page's per-route timing (`log_setup.RouteTiming`, line `route.window`);
- the live stream's hub counters (`pipeline/live_hub.py`, line `hub.window`).

Each source adds to its tally with `note`-style calls that cost a few additions; `resources.flush` calls `flush_all` at
each window's end, which writes a line for each tally that saw something and starts it again. Memory only: it reads
nothing, takes no write turn and sends nothing. A tally keeps at most `SAMPLES` figures for its percentiles."""

import math
from collections.abc import Callable

from app import db, night_log

#: The most figures a tally keeps for its percentiles; past it, a figure replaces the oldest in turn.
SAMPLES = 4096
#: The lateness a line counts as slow (seconds), against a 45 to 150 second pace gap.
SLOW = (2.0, 10.0)


def percentile(sorted_figures: list[float], share: float) -> float:
    if not sorted_figures:
        return 0.0
    return sorted_figures[min(len(sorted_figures) - 1, math.ceil(share * len(sorted_figures)) - 1)]


class Tally:
    """Counts, sum, maximum and a bounded sample of one figure's seconds, for one line a window."""

    def __init__(self) -> None:
        self.n = 0
        self.total = 0.0
        self.most = 0.0
        #: A source's own count beside the figures (the route's 5xx answers).
        self.errors = 0
        self.samples: list[float] = []

    def add(self, seconds: float) -> None:
        seconds = max(seconds, 0.0)
        if len(self.samples) < SAMPLES:
            self.samples.append(seconds)
        else:
            self.samples[self.n % SAMPLES] = seconds
        self.n += 1
        self.total += seconds
        self.most = max(self.most, seconds)

    def fields(self) -> dict[str, object]:
        ordered = sorted(self.samples)
        return {"n": self.n, "sum_s": self.total, "max_s": self.most, "p50_s": percentile(ordered, 0.5),
                "p95_s": percentile(ordered, 0.95)}


#: One tally for each gate (`lease`, `turn`).
_gates: dict[str, Tally] = {}
#: What each source writes at a window's end.
_flushers: list[Callable[[], None]] = []


def register(flusher: Callable[[], None]) -> None:
    """Add a source's writer once (the same function is not added twice)."""
    if flusher not in _flushers:
        _flushers.append(flusher)


def late(gate: str, seconds: float) -> None:
    """A read on `gate` began `seconds` after it was allowed to. Debug mode only; never raises."""
    try:
        if night_log.debug_on():
            _gates.setdefault(gate, Tally()).add(seconds)
    except Exception:
        return


def turn_ended(waited: float, held: float | None) -> None:
    """`db.turn_ends`: a writer's turn is over; the seconds it waited for the turn count as the turn's lateness."""
    late("turn", waited)


def flush_gates() -> None:
    """One `gate.late` line for each gate that saw a start in the window, then start again."""
    tallies = dict(_gates)
    _gates.clear()
    for gate, tally in sorted(tallies.items()):
        slow = [sum(1 for s in tally.samples if s > limit) for limit in SLOW]
        night_log.emit_debug("gate", "gate.late", gate=gate, **tally.fields(), over_2s=slow[0], over_10s=slow[1])


def install() -> None:
    """Start the sources every program has (the write turn's lateness) and the gate line's writer. Debug mode only: with
    it off nothing is hooked. Called once at a program's start, and again harmlessly."""
    if not night_log.debug_on():
        return
    if turn_ended not in db.turn_ends:
        db.turn_ends.append(turn_ended)
    register(flush_gates)


def uninstall() -> None:
    if turn_ended in db.turn_ends:
        db.turn_ends.remove(turn_ended)
    _gates.clear()


def flush_all() -> None:
    """The window is over: every source writes its line. Never raises; a source that fails is skipped."""
    for flusher in list(_flushers):
        try:
            flusher()
        except Exception:
            continue
