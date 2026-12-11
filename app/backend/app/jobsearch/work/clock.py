"""The time ledger (the owner, 2026-12-01: "be sure to look at more than token costs. Look at bandwidth. Time. System
performance."): where a night's worker-time went, by function (`work/functions.py`), and how much of it was work.

`span(function)` marks one piece of work (a board read, a posting read, a queue handler, a mail read, a browser item's
try) and records its **worker-seconds W** (`perf_counter`). Spans in one task nest exclusively: the inner span's seconds
are taken out of the outer's, so nothing is counted twice. Spans of concurrent child tasks are inclusive (each
task's own
time, in parallel), so W can exceed the wall clock; **C**, the function's wall-seconds, is the time at least one span of
the function was open, so it never exceeds the window, and is never summed across functions.

Inside a span, `wait(category)` times a wait: a `pace`, `dwell`, `offset` or `page_gap` wait is the owner's mandated
pace, not work, and is left out of `W_net`; `net` (a request in flight), `lease`, `flight`, `gate`, `turn_wait`,
`backoff`, `bot_wait` are waits that are the app's own work. `cpu()` times a stretch of synchronous work. What the
categories do not explain is `other` (W less their sum): never hidden. A wait inside a wait in one task is the same wait
(as `fetch/time_box.Box` has it): the outer one's category counts. Counters are monotonic and never reset; the flush
(`resources.flush`) writes the change of each window. Memory only; reads nothing and sends nothing."""

import asyncio
import contextlib
import contextvars
import time
from collections.abc import Iterator
from dataclasses import dataclass, field

CATEGORIES = ("net", "cpu", "dwell", "pace", "offset", "page_gap", "lease", "flight", "gate", "turn_wait", "backoff",
              "bot_wait", "other")
#: The waits the owner's pace puts in front of the work: not counted as work (`W_net = W - these`).
NOT_WORK = ("pace", "dwell", "offset", "page_gap")

#: A test replaces them.
PERF = time.perf_counter
THREAD = time.thread_time


@dataclass
class Row:
    """One function's monotonic totals."""

    w: float = 0.0
    c: float = 0.0
    spans: int = 0
    cats: dict[str, float] = field(default_factory=dict)
    depth: int = 0
    opened: float = 0.0


_rows: dict[str, Row] = {}


def row(function: str) -> Row:
    found = _rows.get(function)
    if found is None:
        found = _rows[function] = Row()
    return found


class Span:
    def __init__(self, function: str, parent: "Span | None", task: int) -> None:
        self.function, self.parent, self.task = function, parent, task
        self.began = PERF()
        self.inner = 0.0  # seconds of spans of this task nested inside this one
        #: the waits of this task inside the span, nested spans' too (the line of one item says them: `open_split`)
        self.cats: dict[str, float] = {}


SPAN: contextvars.ContextVar[Span | None] = contextvars.ContextVar("clock_span", default=None)
#: The task whose wait is open in this context: a wait inside it, in the same task, is the same wait.
_WAIT: contextvars.ContextVar[int | None] = contextvars.ContextVar("clock_wait", default=None)


def _task() -> int:
    try:
        task = asyncio.current_task()
    except RuntimeError:
        task = None
    return id(task) if task is not None else 0


@contextlib.contextmanager
def span(function: str) -> Iterator[Span]:
    """Record the worker-seconds of the block under `function`. Never raises on its own account."""
    parent = SPAN.get()
    mine = Span(function, parent, _task())
    total = row(function)
    if total.depth == 0:
        total.opened = mine.began
    total.depth += 1
    token = SPAN.set(mine)
    try:
        yield mine
    finally:
        SPAN.reset(token)
        end = PERF()
        whole = max(end - mine.began, 0.0)
        total.w += max(whole - mine.inner, 0.0)
        total.spans += 1
        total.depth -= 1
        if total.depth == 0:
            total.c += max(end - total.opened, 0.0)
        if parent is not None and parent.task == mine.task:
            parent.inner += whole


def _add(function: str, category: str, seconds: float) -> None:
    cats = row(function).cats
    cats[category] = cats.get(category, 0.0) + max(seconds, 0.0)


@contextlib.contextmanager
def wait(category: str) -> Iterator[None]:
    """Time a wait inside a span, under `category` (a name outside `CATEGORIES` is `other`). Outside a span nothing is
    recorded. A wait inside another wait of the same task is part of it."""
    current = SPAN.get()
    me = _task()
    if current is None or _WAIT.get() == me:
        yield
        return
    category = category if category in CATEGORIES else "other"
    token = _WAIT.set(me)
    began = PERF()
    try:
        yield
    finally:
        _WAIT.reset(token)
        waited = PERF() - began
        _add(current.function, category, waited)
        up: Span | None = current
        while up is not None and up.task == me:  # the spans this one is inside, in this task, see it too
            up.cats[category] = up.cats.get(category, 0.0) + max(waited, 0.0)
            up = up.parent


@contextlib.contextmanager
def cpu() -> Iterator[None]:
    """Time a stretch of synchronous work (no awaits in it) by the thread's CPU time, under `cpu`."""
    current = SPAN.get()
    began = THREAD()
    try:
        yield
    finally:
        if current is not None:
            _add(current.function, "cpu", THREAD() - began)


class Meter:
    """One stretch's wall seconds and the loop thread's CPU seconds, for a line of debug mode (`queue/loop.py`'s
    `handler.run`). `start` and `stop` are each taken once; `stop` before `start` or twice changes nothing. The CPU is
    the calling thread's (`time.thread_time`) over the stretch: the other tasks the loop ran meanwhile are in it, and
    the SQLite worker threads' time is not. Memory only."""

    def __init__(self) -> None:
        self.began: float | None = None
        self.wall = 0.0
        self.cpu = 0.0
        self._cpu_began = 0.0
        self._done = False

    def start(self) -> None:
        self.began, self._cpu_began, self._done = PERF(), THREAD(), False

    def stop(self) -> None:
        if self.began is not None and not self._done:
            self.wall, self.cpu, self._done = max(PERF() - self.began, 0.0), max(THREAD() - self._cpu_began, 0.0), True


def open_split() -> tuple[float, dict[str, float]] | None:
    """The span open now, as (its seconds so far, its waits by category), nested spans' time included: what the line of
    one item (`browser.item`) says of where its time went. None when no span is open."""
    span = SPAN.get()
    if span is None:
        return None
    return max(PERF() - span.began, 0.0), dict(span.cats)


def snapshot() -> dict[str, dict]:
    """Every function's totals so far: `{w, c, spans, cats}`. The wall-seconds of a function with a span open now
    include the open stretch, so a window's change of C is never larger than the window."""
    now = PERF()
    out: dict[str, dict] = {}
    for function, r in _rows.items():
        wall = r.c + (max(now - r.opened, 0.0) if r.depth > 0 else 0.0)
        out[function] = {"w": r.w, "c": wall, "spans": r.spans, "cats": dict(r.cats)}
    return out


def split(w: float, cats: dict[str, float]) -> dict[str, float]:
    """The categories of `w` worker-seconds with `other` filled in: `other = w - sum(categories)` (never negative; what
    the categories explain is capped at `w`)."""
    named = {k: v for k, v in cats.items() if k != "other" and v > 0}
    explained = sum(named.values())
    if explained > w:  # concurrent children's waits can add up to more than the span's own time: scale to W
        scale = w / explained if explained else 0.0
        named = {k: v * scale for k, v in named.items()}
        explained = sum(named.values())
    named["other"] = max(w - explained, 0.0)  # a wait that named no category is in here too
    return named


def w_net(w: float, cats: dict[str, float]) -> float:
    """W less the owner's mandated pace (`NOT_WORK`)."""
    return max(w - sum(cats.get(k, 0.0) for k in NOT_WORK), 0.0)


def reset() -> None:
    """Forget everything (a test's start; a program never resets: the counters are monotonic)."""
    _rows.clear()
