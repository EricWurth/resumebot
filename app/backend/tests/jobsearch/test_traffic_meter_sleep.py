"""The traffic meter's window wait is its own sleep: a test that makes `asyncio.sleep` return at once (the fetcher's
waits are recorded, not made) must not turn the meter's loop into a busy loop that never lets the test run
(found in the 2.49.0 review: `test_polite_added.py` alone hung at 100% CPU)."""

import asyncio

from app.jobsearch.fetch import traffic


async def test_a_sleep_that_returns_at_once_does_not_spin_the_meter(monkeypatch):
    real_sleep = asyncio.sleep
    flushes: list[bool] = []
    meter = traffic.Meter()

    def flush(final=False):
        flushes.append(final)
        if len(flushes) > 3:
            raise RuntimeError("the window ended again and again: the loop spun")

    monkeypatch.setattr(meter, "flush", flush)

    async def instant(seconds, *args):
        return None

    monkeypatch.setattr(asyncio, "sleep", instant)
    meter.ensure_started()
    assert meter.task is not None
    for _ in range(50):
        await real_sleep(0)
    task = meter.task
    task.cancel()
    assert flushes.count(False) == 0, "the window did not end: the meter slept the real wait"
    assert not task.done() or task.cancelled() or task.exception() is None
