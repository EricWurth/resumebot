"""A shared page browser whose browser died (window closed, process killed) is let go and started again, not kept as a
dead handle while reads keep coming (the idle close never fires while they do). Fake drivers only."""

import contextlib

import pytest

from app.jobsearch.browser import camoufox as cf
from app.jobsearch.browser import code as bc


class Driver:
    made: list["Driver"] = []

    def __init__(self) -> None:
        self.dead = False
        self.started = self.stopped = False
        Driver.made.append(self)

    async def start(self) -> None:
        self.started = True

    async def stop(self) -> None:
        self.stopped = True

    @contextlib.asynccontextmanager
    async def tab(self):
        if self.dead:
            raise bc.BrowserUnavailable("a tab of the page browser would not open: the browser has been closed")
        yield object()


async def test_a_read_after_the_browser_died_starts_a_new_browser_instead_of_failing_until_idle():
    Driver.made = []
    shared = cf.SharedBrowser(make=Driver, idle=3600)
    async with shared.tab("jobs.example.test") as (first, _):
        pass
    first.dead = True  # the owner closed the visible window; reads keep coming, so the idle close never runs
    async with shared.tab("jobs.example.test") as (second, _):
        pass
    assert second is not first and second.started and first.stopped
    async with shared.tab("jobs.example.test") as (third, _):
        assert third is second
    await shared.close()


async def test_a_dead_browser_that_stays_dead_is_one_failure_not_a_loop():
    Driver.made = []

    class Never(Driver):
        async def start(self) -> None:
            await super().start()
            self.dead = True

    shared = cf.SharedBrowser(make=Never, idle=3600)
    with pytest.raises(bc.BrowserUnavailable):
        async with shared.tab("jobs.example.test"):
            pass
    assert len(Never.made) == 2 and all(d.stopped for d in Never.made)
    await shared.close()


async def test_a_dead_browser_discarded_under_two_readers_leaves_no_count_behind_and_the_idle_close_is_set():
    Driver.made = []
    shared = cf.SharedBrowser(make=Driver, idle=3600)
    async with contextlib.AsyncExitStack() as holder:
        first, _ = await holder.enter_async_context(shared.tab("a.example.test"))  # reader A holds a tab
        first.dead = True  # the window is closed: reader B's tab will not open, B retries on a new browser
        async with shared.tab("b.example.test") as (second, _):
            assert second is not first
        # B has left; A (on the abandoned driver) leaves as the stack closes
    assert shared.users == 0
    assert shared._timer is not None  # the idle close is scheduled
    await shared.close()
