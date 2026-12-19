"""What one handler run did in the database and how long each of its steps took, for its `handler.run` line
(`loop.say_run`; debug mode only, memory only). The run's `RunTrace` is in `RUN` for its task and the tasks it starts,
and is None outside a run and with debug mode off, when `step` does nothing.

The code that runs the steps names them, where they are run (`with steps.step("advance"):` in the pipeline's turn): the
code a transaction began in is often a helper several steps share. Names, places and numbers only: never a statement, a
row or a key."""

import contextlib
import time
from collections.abc import Callable, Iterator
from contextvars import ContextVar

#: How many places outside a named step a line says (the longest first; the rest are one sum, `rest`), and the most a
#: run keeps.
PLACES_SAID, PLACES_KEPT = 4, 40
#: The clock of a step's wall time. A test replaces it.
PERF: Callable[[], float] = time.perf_counter


def _figures(row: list[float]) -> str:
    count, *seconds = row
    return ":".join([str(int(count)), *(str(round(s, 3)) for s in seconds)])


class RunTrace:
    """The writer's turns a run took (how many, the seconds it waited for the file's turn and held it), the readers'
    transactions, how many other handlers were in flight, and its steps: for each name the times it ran, its wall
    seconds (readers, turn and everything between them) and the turn's seconds held and waited inside it. A transaction
    outside a named step is kept by its place (`module.function:line`, the code that began it), with the wall seconds of
    the transaction; a reader there is placed only when it held over `db.READ_PLACE_SECONDS`. Every transaction of the
    run's task lands here through `db.turn_ends` and `db.watchers` (`loop.trace_runs`)."""

    def __init__(self) -> None:
        self.others = 0
        self.turns = self.busy = self.reads = 0
        self.held = self.waited = self.read_held = 0.0
        self.steps: dict[str, list[float]] = {}  # name -> [count, wall, held, waited]
        self.places: dict[str, list[float]] = {}  # place -> the same
        self.now: str | None = None  # the step under way
        self._began = 0.0

    def begin(self, name: str) -> None:
        """The step `name` is under way from here; the one before it, if any, has ended."""
        self.end()
        self.now, self._began = name, PERF()
        self.steps.setdefault(name, [0.0, 0.0, 0.0, 0.0])

    def end(self) -> None:
        if self.now is not None:
            row = self.steps[self.now]
            row[0] += 1
            row[1] += max(PERF() - self._began, 0.0)
            self.now = None

    def _place(self, place: str | None, wall: float, held: float, waited: float) -> None:
        bits = (place or "?").split(" < ")[0].split(":")
        name = f"{bits[0].rsplit('.', 1)[-1]}.{bits[1]}:{bits[2]}" if len(bits) >= 3 else "?"
        if name not in self.places and len(self.places) >= PLACES_KEPT:
            name = "other"
        row = self.places.setdefault(name, [0.0, 0.0, 0.0, 0.0])
        for i, more in enumerate((1, wall, held, waited)):
            row[i] += more

    def turn(self, place: str | None, waited: float, held: float | None) -> None:
        self.turns += 1
        self.waited += waited
        if held is None:
            self.busy += 1
        else:
            self.held += held
        if self.now is not None:
            row = self.steps[self.now]
            row[2] += held or 0.0
            row[3] += waited
        else:
            self._place(place, waited + (held or 0.0), held or 0.0, waited)

    def read(self, place: str | None, held: float) -> None:
        self.reads += 1
        self.read_held += held
        if place and self.now is None:
            self._place(place, held, 0.0, 0.0)

    def fields(self, wall: float, *, steps: bool) -> dict[str, object]:
        """The line's fields: the handlers in flight beside it, the turns (count, seconds held and waited), the readers
        (count, seconds), the wall seconds in no transaction of its own (`unseen_s`: pages, CPU, waits), and for the
        stepped topics `s1`, `s2` and so on, the longest first, as `name:count:wall:held:waited`: every named step, and
        the `PLACES_SAID` longest places outside one, with the other places summed in `rest`."""
        out: dict[str, object] = {
            "others": self.others, "turns": self.turns, "turn_held_s": round(self.held, 3),
            "turn_wait_s": round(self.waited, 3), "reads": self.reads, "read_s": round(self.read_held, 3),
            "unseen_s": round(max(wall - self.held - self.waited - self.read_held, 0.0), 3)}
        if self.busy:
            out["busy"] = self.busy
        if steps:
            def longest(kv: tuple[str, list[float]]) -> tuple[float, str]:
                return -kv[1][1], kv[0]

            places = sorted(self.places.items(), key=longest)
            said = sorted([*self.steps.items(), *places[:PLACES_SAID]], key=longest)
            for i, (name, row) in enumerate(said, start=1):
                out[f"s{i}"] = f"{name}:{_figures(row)}"
            if left := [row for _, row in places[PLACES_SAID:]]:
                out["rest"] = _figures([sum(column) for column in zip(*left, strict=True)])
        return out


#: The run in this task (and the tasks it starts). None outside a run.
RUN: ContextVar[RunTrace | None] = ContextVar("queue_run_trace", default=None)


@contextlib.contextmanager
def step(name: str) -> Iterator[Callable[[str], None]]:
    """The block is the step `name` of the handler run it is in. It yields `then`: called with a name, the step under
    way ends there and the named one begins (for steps that follow one another inside one call). Outside a traced run,
    or inside another step, which it is part of, it does nothing."""
    run = RUN.get()
    if run is None or run.now is not None:
        yield lambda _name: None
        return
    run.begin(name)
    try:
        yield run.begin
    finally:
        run.end()
