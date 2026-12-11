"""The virtual clock of the night simulator: an event loop whose time is a number, and a sweep that puts every clock of
the app on that number for the length of one run (docs/qa.md, the night layer).

`VirtualLoop` is an ordinary selector loop with one change: when nothing is ready and no thread is out working for the
loop, instead of sleeping until the next timer it moves its own time to that timer. So a night of hours passes in the
time its code takes to run, and the same code (timers, locks, `asyncio.sleep`, `wait_for`) runs unchanged. A thread the
loop handed work to (`run_in_executor`, which `asyncio.to_thread` calls) is counted while it works: with one out, the
loop waits for it on the real selector and moves no virtual time, so what a thread does never overlaps a jump and a
run is the same every time. The database has no thread at all in a night: aiosqlite's work is run inline (the
spike's finding: the thread hop was most of what a database call cost, and it made the order of events depend on the
system's scheduling).

`swept` is the sweep: `time.monotonic`, `perf_counter` and `time` say the virtual time; every module of the app that
holds one of them under a name of its own (`clock = time.monotonic`, `from time import monotonic`) is rebound; every
`datetime` the app imported is rebound to a subclass whose `now()` is the epoch plus the virtual time (so `utc_now`,
the models' defaults, `work/hours.py` and the rest of the code that calls `datetime.now(` read it); and aiosqlite's
connections are made to run inline. Time is kept in whole microseconds, so a run reaches the same instants every
time. Every name it changed is put back as it was, whatever happens, and `snapshot` is how a test says so.
Nothing here is imported from the app's restricted folder, and nothing is a test of anything: `test_clock.py` is."""

import asyncio
import contextlib
import datetime as datetime_module
import importlib
import math
import pkgutil
import sys
import time
from collections.abc import Callable, Coroutine, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

#: A Monday 00:00 in the owner's zone, which the tests pin at UTC: every scenario starts here.
EPOCH = datetime(2026, 11, 30, tzinfo=UTC)
_MONOTONIC_BASE = 1_048_576.0
#: How long a loop with a thread out waits on the real selector before it looks again (real seconds).
_THREAD_LOOK = 30.0

_REAL_DATETIME = datetime
_CLOCKS = ("monotonic", "monotonic_ns", "perf_counter", "perf_counter_ns", "time", "time_ns")
_REAL_CLOCKS = {name: getattr(time, name) for name in _CLOCKS}


class Clock:
    """Virtual time, kept as whole microseconds since the scenario's start so that no sum of delays drifts: the same
    scenario reaches the same instants to the last digit. `monotonic` is what the loop and the app's monotonic clocks
    say, `wall` and `now` what its wall clocks say."""

    def __init__(self) -> None:
        self.us = 0

    @property
    def t(self) -> float:
        """Seconds since the start, on the microsecond."""
        return self.us / 1e6

    def advance_to(self, when: float) -> None:
        """Move to the loop instant `when` (a `monotonic` reading) or, if it is past, stay: the least microsecond whose
        reading is not before it, so the timer that asked is due."""
        exact = (when - _MONOTONIC_BASE) * 1e6
        # float noise is not a microsecond
        needed = round(exact) if abs(exact - round(exact)) < 1e-3 else math.ceil(exact)
        while _MONOTONIC_BASE + needed / 1e6 < when:
            needed += 1
        self.us = max(self.us, needed)

    def monotonic(self) -> float:
        return _MONOTONIC_BASE + self.us / 1e6

    def wall(self) -> float:
        return EPOCH.timestamp() + self.us / 1e6

    def now(self) -> datetime:
        return EPOCH + timedelta(microseconds=self.us)

    def readings(self) -> dict[Callable, Callable]:
        """Each real clock function, and the function that says the virtual time in its place."""
        real = _REAL_CLOCKS
        return {
            real["monotonic"]: self.monotonic,
            real["monotonic_ns"]: lambda: int(self.monotonic() * 1e9),
            real["perf_counter"]: self.monotonic,
            real["perf_counter_ns"]: lambda: int(self.monotonic() * 1e9),
            real["time"]: self.wall,
            real["time_ns"]: lambda: int(self.wall() * 1e9),
        }


def _waiting(loop: asyncio.AbstractEventLoop) -> str:
    """Where each task of a stuck loop stands (the chain of what it awaits), for the error that says it is stuck."""
    stands = []
    for task in asyncio.all_tasks(loop):
        chain, awaiting = [], task.get_coro()
        while awaiting is not None:
            frame = getattr(awaiting, "cr_frame", None) or getattr(awaiting, "gi_frame", None)
            if frame is not None:
                chain.append(f"{frame.f_code.co_filename.rsplit(chr(92), 1)[-1]}:{frame.f_lineno}")
            awaiting = getattr(awaiting, "cr_await", None) or getattr(awaiting, "gi_yieldfrom", None)
        stands.append(f"{task.get_name()} at {' > '.join(chain)}")
    return "; ".join(stands)


class _Selector:
    """The loop's selector. It waits for nothing: with no thread out it moves the loop's time to the next timer and asks
    the real selector for what is ready now; with a thread out it waits on the real one for the thread's answer."""

    def __init__(self, real, loop: "VirtualLoop") -> None:
        self._real = real
        self._loop = loop

    def select(self, timeout: float | None = None):
        loop = self._loop
        if loop.out > 0:  # a thread is out: wait for it, unless something is ready to run now
            return self._real.select(0 if timeout == 0 else _THREAD_LOOK)
        if timeout is None:
            raise RuntimeError("the virtual loop has nothing ready, no timer and no thread out: a task waits for "
                               "something that will never come: " + _waiting(loop))
        if timeout > 0:
            ahead = loop._scheduled  # type: ignore[attr-defined]  # the loop's heap of timers: the earliest is the target
            loop.clock.advance_to(ahead[0]._when if ahead else loop.time() + timeout)
        return self._real.select(0)

    def __getattr__(self, name: str):
        return getattr(self._real, name)


class VirtualLoop(asyncio.SelectorEventLoop):
    """A selector loop on virtual time. `out` counts the threads out working for it."""

    def __init__(self, clock: Clock | None = None) -> None:
        super().__init__()
        self.clock = clock or Clock()
        # a timer is due at its instant (the platform's own tick, 15 ms, would fire it early)
        self._clock_resolution = 1e-7
        self.out = 0
        self._selector = _Selector(self._selector, self)

    def time(self) -> float:
        return self.clock.monotonic()

    def _handed_back(self, _future) -> None:
        self.out -= 1

    def run_in_executor(self, executor, func, *args):
        """`asyncio.to_thread` and every `run_in_executor` come through here: the thread hop is counted."""
        self.out += 1  # before the thread can start: it may read the count
        try:
            future = super().run_in_executor(executor, func, *args)
        except BaseException:
            self.out -= 1
            raise
        future.add_done_callback(self._handed_back)
        return future


class _InlineQueue:
    """aiosqlite's queue of work for its thread, with no thread: an item (a future and a function) is run at once, in
    the loop's own thread, and its answer reaches the future on the loop's next turn, as a thread's would. Every road
    to the thread (aiosqlite's own calls, and SQLAlchemy's, which puts to the queue itself) passes here. In a night
    there is one thread, so a database call takes the same virtual time however long it takes in real time, and the
    order of events never depends on which thread the system woke first. The one writer's turn the app keeps
    (`db._guard`) is what stops a call waiting for a lock another task of the same thread holds."""

    def put_nowait(self, item) -> None:
        future, function = item
        try:
            result = function()
        except BaseException as error:  # noqa: B036  (what the thread does: the error goes to the awaiting task)
            if future is not None:
                future.get_loop().call_soon(_answer, future, None, error)
            return
        if future is not None:
            future.get_loop().call_soon(_answer, future, result, None)

    put = put_nowait


def _answer(future: asyncio.Future, result, error: BaseException | None) -> None:
    if future.done():
        return
    if error is not None:
        future.set_exception(error)
    else:
        future.set_result(result)


class _NoThread:
    """The thread aiosqlite starts for a connection, which a night does without."""

    daemon = True

    def start(self) -> None:
        return None

    def is_alive(self) -> bool:
        return False

    def join(self, timeout: float | None = None) -> None:
        return None


def _aiosqlite_inline() -> contextlib.AbstractContextManager[None]:
    """A connection made while this is on runs its work inline (`_InlineQueue`), not on a thread of its own."""
    import aiosqlite.core as core

    @contextlib.contextmanager
    def swap() -> Iterator[None]:
        real_init = core.Connection.__init__

        def init(self, *args, **kwargs) -> None:
            real_init(self, *args, **kwargs)
            self._tx = _InlineQueue()
            self._thread = _NoThread()

        core.Connection.__init__ = init  # type: ignore[method-assign]
        try:
            yield
        finally:
            core.Connection.__init__ = real_init  # type: ignore[method-assign]

    return swap()


class _DatetimeKind(type):
    """`isinstance(x, datetime)` stays true of every real datetime, wherever it was made."""

    def __instancecheck__(cls, instance: object) -> bool:
        return isinstance(instance, _REAL_DATETIME)

    def __subclasscheck__(cls, subclass: type) -> bool:
        return issubclass(subclass, _REAL_DATETIME)


def _virtual_datetime(clock: Clock) -> type:
    class VirtualDatetime(_REAL_DATETIME, metaclass=_DatetimeKind):  # type: ignore[misc]
        """`datetime` for the app's modules: `now()` is the epoch plus the virtual time; whatever else it makes is a
        real datetime."""

        def __new__(cls, *args: Any, **kwargs: Any):
            return _REAL_DATETIME(*args, **kwargs)

        @classmethod
        def now(cls, tz=None):
            moment = clock.now()
            return moment.astimezone(tz) if tz is not None else moment.replace(tzinfo=None)

        @classmethod
        def utcnow(cls):
            return clock.now().replace(tzinfo=None)

        @classmethod
        def today(cls):
            return clock.now().replace(tzinfo=None)

    return VirtualDatetime


def import_the_app() -> None:
    """Import every module of the app, so the sweep reaches each one: a module first imported during a run would capture
    the real clocks. Done once per process; a module that does not import here (an optional dependency) is left."""
    if getattr(import_the_app, "done", False):
        return
    import app

    for info in pkgutil.walk_packages(app.__path__, "app."):
        if info.name.endswith("__main__") or ".restricted" in info.name:
            continue
        with contextlib.suppress(Exception):
            importlib.import_module(info.name)
    import_the_app.done = True  # type: ignore[attr-defined]


def _app_modules() -> list[Any]:
    return [m for name, m in list(sys.modules.items()) if m is not None and (name == "app" or name.startswith("app."))]


def snapshot() -> dict[str, Any]:
    """What the sweep touches, as it is now: the `time` functions and every name of an app module that holds one of the
    clocks or the `datetime` class. Compared before and after a run, it says whether the sweep left anything behind."""
    held: dict[str, Any] = {f"time.{name}": getattr(time, name) for name in _CLOCKS}
    held["datetime.datetime"] = datetime_module.datetime
    watched = {*_REAL_CLOCKS.values(), _REAL_DATETIME}
    for module in _app_modules():
        for name, value in list(vars(module).items()):
            if _is_watched(value, watched):
                held[f"{module.__name__}.{name}"] = value
    return held


def _is_watched(value: object, watched: set) -> bool:
    try:
        return value in watched or type(value) is _DatetimeKind
    except TypeError:  # an unhashable value is none of them
        return False


@contextlib.contextmanager
def swept(clock: Clock) -> Iterator[None]:
    """Put every clock of the app on `clock` until the block ends, then put each name back exactly as it was."""
    import_the_app()
    readings = clock.readings()
    virtual_datetime = _virtual_datetime(clock)
    changed: list[tuple[Any, str, Any]] = []
    for module in _app_modules():
        for name, value in list(vars(module).items()):
            try:
                if value is _REAL_DATETIME:
                    new = virtual_datetime
                elif value in readings:
                    new = readings[value]
                else:
                    continue
            except TypeError:
                continue
            changed.append((module, name, value))
            setattr(module, name, new)
    saved = {name: getattr(time, name) for name in _CLOCKS}
    try:
        for real, new in readings.items():
            setattr(time, real.__name__, new)
        datetime_module.datetime = virtual_datetime  # type: ignore[misc]  # `import datetime` reads it too
        with _aiosqlite_inline():
            yield
    finally:
        for name, real in saved.items():
            setattr(time, name, real)
        datetime_module.datetime = _REAL_DATETIME  # type: ignore[misc]
        for module, name, value in reversed(changed):
            setattr(module, name, value)


def run_virtual(main: Callable[[Clock], Coroutine[Any, Any, Any]]) -> Any:
    """Run `main(clock)` to its end on a `VirtualLoop` with the sweep on, and return what it returns. The loop is
    closed, and the sweep undone, whatever `main` does."""
    clock = Clock()
    loop = VirtualLoop(clock)
    try:
        with swept(clock):
            return loop.run_until_complete(main(clock))
    finally:
        try:
            loop.run_until_complete(loop.shutdown_asyncgens())
        finally:
            loop.close()


def virtual(test: Callable[..., Coroutine[Any, Any, Any]]) -> Callable[..., Any]:
    """Run an async test on the virtual clock (`run_virtual`), so a wait or a time limit in it takes no real time and a
    loaded machine cannot change which comes first. The test's fixtures reach it as ever; it is told no clock."""
    import functools

    @functools.wraps(test)
    def run(*args: Any, **kwargs: Any) -> Any:
        async def main(_clock: Clock) -> Any:
            return await test(*args, **kwargs)

        return run_virtual(main)

    return run
