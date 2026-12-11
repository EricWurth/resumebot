"""The virtual clock (`_clock.py`) on its own: the loop jumps over idle time and waits for a thread that is out, the
sweep reaches every clock the app reads, and what the sweep changed is put back. No database, no app code but its
clocks."""

import asyncio
import datetime as datetime_module
import threading
import time
from datetime import UTC, datetime, timedelta

import aiosqlite
import pytest

from tests.night._clock import EPOCH, Clock, VirtualLoop, import_the_app, run_virtual, snapshot


def test_the_loop_jumps_over_idle_time_in_no_real_time():
    async def main(clock: Clock):
        await asyncio.sleep(3600)
        await asyncio.sleep(24 * 3600)
        return clock.t

    import_the_app()  # once for the process: about a second
    began = time.perf_counter()
    assert run_virtual(main) == 25 * 3600
    assert time.perf_counter() - began < 1.0


def test_timers_fire_in_order_and_at_their_own_instant():
    seen: list[tuple[str, float]] = []

    async def main(clock: Clock):
        async def after(name: str, seconds: float):
            await asyncio.sleep(seconds)
            seen.append((name, clock.t))

        await asyncio.gather(after("c", 30), after("a", 10), after("b", 20))
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(asyncio.sleep(100), timeout=5)
        return clock.t

    assert run_virtual(main) == 35.0
    assert seen == [("a", 10.0), ("b", 20.0), ("c", 30.0)]


def test_a_thread_that_is_out_holds_the_clock_still_until_it_answers():
    seen: list[float] = []

    async def main(clock: Clock):
        loop = asyncio.get_running_loop()
        assert isinstance(loop, VirtualLoop)
        started = threading.Event()

        def work() -> float:
            started.set()
            seen.append(clock.t)  # nothing else ran in the loop's time while this was out
            seen.append(float(loop.out))
            return clock.t

        sleeper = asyncio.create_task(asyncio.sleep(50))
        got = await asyncio.to_thread(work)
        assert loop.out == 0, "the answer has reached the loop: no thread is out"
        await sleeper
        return got, clock.t

    assert run_virtual(main) == (0.0, 50.0)
    assert seen == [0.0, 1.0]


def test_aiosqlite_runs_its_work_inline_on_the_loops_own_thread():
    seen: list[object] = []

    async def main(clock: Clock):
        async with aiosqlite.connect(":memory:") as conn:
            sleeper = asyncio.create_task(asyncio.sleep(10))
            await conn._execute(lambda: seen.extend([clock.t, threading.get_ident()]))
            cursor = await conn.execute("select 1")
            assert (await cursor.fetchone()) == (1,)
            await sleeper
        return clock.t

    assert run_virtual(main) == 10.0
    assert seen == [0.0, threading.get_ident()], "no thread: the database call took no time and no other thread"


def test_a_wait_for_nothing_is_an_error_and_not_a_hang():
    async def main(clock: Clock):
        await asyncio.get_running_loop().create_future()

    with pytest.raises(RuntimeError, match="never come"):
        run_virtual(main)


def test_the_sweep_reaches_every_clock_the_app_reads():
    from app import egress, http_guard, timeutil
    from app.jobsearch import models
    from app.jobsearch.fetch import light_check, polite, refusal_log, traffic
    from app.jobsearch.work import heartbeat, hours, resources

    default = models.HandOut.__table__.c.created_at.default.arg  # `lambda: datetime.now(UTC)`

    async def main(clock: Clock):
        await asyncio.sleep(2 * 3600 + 5)
        expected = EPOCH + timedelta(seconds=clock.t)
        assert timeutil.utc_now() == expected
        assert datetime_module.datetime.now(UTC) == expected
        assert default(None) == expected, "a model's default_factory"
        assert timeutil.owner_today() == expected.date()
        assert hours.cell_start(timeutil.utc_now()) == EPOCH + timedelta(hours=2)
        monotonic = clock.monotonic()
        for read in (time.monotonic, time.perf_counter, asyncio.get_running_loop().time, egress.clock,
                     http_guard.clock, light_check.clock, polite.CLOCK, refusal_log.CLOCK, traffic.CLOCK,
                     heartbeat.CLOCK, resources.CLOCK):
            assert read() == monotonic, read
        assert time.time() == expected.timestamp()
        assert time.monotonic_ns() == int(monotonic * 1e9)
        made = datetime_module.datetime(2026, 1, 1)
        assert type(made) is datetime and isinstance(made, datetime_module.datetime), "a datetime made by hand"
        assert datetime_module.datetime.fromisoformat("2026-12-01T00:00:00+00:00").year == 2026
        return True

    assert run_virtual(main)


def test_the_sweep_puts_back_every_name_it_changed():
    import_the_app()  # the snapshot is of the imported app, whichever test a worker runs first
    before = snapshot()
    real = {n: getattr(time, n) for n in ("monotonic", "perf_counter", "time")}

    async def main(clock: Clock):
        assert snapshot() != before, "the sweep is on"
        assert time.monotonic is not real["monotonic"]

    run_virtual(main)
    assert snapshot() == before
    for name, function in real.items():
        assert getattr(time, name) is function
    assert datetime_module.datetime is datetime


def test_the_sweep_puts_everything_back_when_the_night_raises():
    import_the_app()  # as above
    before = snapshot()

    async def main(clock: Clock):
        await asyncio.sleep(1)
        raise ValueError("a night that failed")

    with pytest.raises(ValueError, match="failed"):
        run_virtual(main)
    assert snapshot() == before


def test_no_double_of_a_test_is_left_in_the_apps_clocks_and_waits():
    """The night folder's conftest takes the root doubles over: the pace, the hours, the reads and the fetcher are the
    app's own while a night runs."""
    from app.jobsearch.fetch import groups, light_check, natural, polite
    from app.jobsearch.missions import boards_night
    from app.jobsearch.postings import sourced
    from app.jobsearch.work import hours

    assert groups.sleep is asyncio.sleep
    assert natural.GAP_SECONDS == (45.0, 150.0) and natural.BREAK_EVERY == (4, 7)
    assert polite.RNG.__class__.__name__ == "Random"
    assert polite.make.__name__ != "offline"
    assert light_check.on is True
    assert boards_night.start_in_background.__name__ == "start_in_background"
    assert sourced.start_board_sweep.__name__ == "start_board_sweep"
    assert hours.in_ticked.__name__ == "in_ticked" and hours.in_peak.__name__ == "in_peak"
    assert hours.blackout.__name__ == "blackout"
