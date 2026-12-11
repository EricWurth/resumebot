"""The night layer: a pure checker over a trace of one night, so the owner's rules for a whole night can be read and
tested with no harness (docs/qa.md, the night layer). A `Trace` is what a night left (a ledger of requests and a few
records, `_ledger`); `check` runs every invariant over it and returns the `Violation`s; `assert_clean` fails with the
ledger lines around the first breach. `run` plays a `Scenario` on a virtual clock (`_clock.py`, `_world.py`: the app's
own engine start-up, schedule and work queue over a database of its own, with fake edges, `_fakenet.py`) and makes the
trace the checker reads.

`check` runs the invariants of `_invariants.py` and those of every sibling module named `_invariants_*.py` (each has an
`INVARIANTS` dict of name to function), found by `pkgutil`, so a scenario lane adds its own in a file of its own."""

import importlib
import pkgutil
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

from ._fakenet import Board, Rule
from ._ledger import (
    Backup,
    Claim,
    Fault,
    Handover,
    Lease,
    QueueEvent,
    Read,
    Row,
    RunRecord,
    Settle,
    Start,
    Take,
    TryRise,
    Turn,
)

__all__ = ["Board", "Rule", "Scenario", "Trace", "Violation", "check", "assert_clean", "run"]

Grid = dict[int, frozenset[int]]


@dataclass(frozen=True)
class Scenario:
    """What a night is played on: the grid (weekday, 0 Monday, to its ticked hours), the hosts the user added, the
    job systems read only in the page browser, which host belongs to which job system, each host's pace in seconds,
    the systems that must keep one request in flight, and the seed. For a night to be played: `boards` (the employers'
    boards, each on a host and a job system named by a label that `group_of` and `calm` use too), `rules` (what hosts
    answer other than 200), `days` (how many virtual days) and `restarts` (the seconds from the start at which the
    engine restarts)."""

    grid: Grid = field(default_factory=dict)
    added: frozenset[str] = frozenset()
    page_only: frozenset[str] = frozenset()
    group_of: dict[str, str] = field(default_factory=dict)
    pace: dict[str, float] = field(default_factory=dict)
    calm: frozenset[str] = frozenset()
    seed: int = 0
    boards: tuple[Board, ...] = ()
    rules: tuple[Rule, ...] = ()
    days: int = 1
    restarts: tuple[float, ...] = ()


@dataclass(frozen=True)
class Trace:
    """What a night left. `end` is when the last request finished."""

    scenario: Scenario
    rows: tuple[Row, ...] = ()
    reads: tuple[Read, ...] = ()
    handovers: tuple[Handover, ...] = ()
    turns: tuple[Turn, ...] = ()
    faults: tuple[Fault, ...] = ()
    leases: tuple[Lease, ...] = ()
    backups: tuple[Backup, ...] = ()
    queue: tuple[QueueEvent, ...] = ()
    runs: tuple[RunRecord, ...] = ()
    alive: tuple[str, ...] = ()
    #: The browser queue's night (`_queue.py`): who was given which item, what became of each hold, the sessions the
    #: pool started and the claims it made for them, and the tries that rose.
    takes: tuple[Take, ...] = ()
    settles: tuple[Settle, ...] = ()
    starts: tuple[Start, ...] = ()
    claims: tuple[Claim, ...] = ()
    rises: tuple[TryRise, ...] = ()

    @property
    def end(self) -> float:
        return max((r.t + r.dur for r in self.rows), default=0.0)


@dataclass(frozen=True)
class Violation:
    """One rule broken: which invariant, when (seconds from the start) and a plain sentence."""

    invariant: str
    t: float
    message: str


def _registry() -> dict[str, Callable[[Trace], list[Violation]]]:
    found: dict[str, Callable[[Trace], list[Violation]]] = {}
    for info in sorted(pkgutil.iter_modules(__path__), key=lambda m: m.name):
        if info.name == "_invariants" or info.name.startswith("_invariants_"):
            found.update(importlib.import_module(f"{__name__}.{info.name}").INVARIANTS)
    return found


def check(trace: Trace, only: str | Iterable[str] | None = None) -> list[Violation]:
    """Every violation of every invariant (or of those named in `only`), in the order of the invariants."""
    names = {only} if isinstance(only, str) else None if only is None else set(only)
    out: list[Violation] = []
    for name, invariant in _registry().items():
        if names is None or name in names:
            out.extend(invariant(trace))
    return out


def assert_clean(trace: Trace) -> None:
    """Fail with each violation and the ten ledger lines around the first one."""
    found = check(trace)
    if not found:
        return
    first = found[0]
    near = sorted(trace.rows, key=lambda r: abs(r.t - first.t))[:10]
    lines = [r.line() for r in sorted(near, key=lambda r: r.t)]
    raise AssertionError("\n".join(
        [f"{v.invariant} at t={v.t:.1f}: {v.message}" for v in found] + ["ledger around the first breach:", *lines]))


def run(scenario: Scenario) -> Trace:
    """Play `scenario` on a virtual clock and return its trace."""
    from . import _world

    return _world.play(scenario)
