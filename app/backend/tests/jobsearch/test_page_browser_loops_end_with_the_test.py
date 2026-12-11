"""A shared page browser a test leaves up has its own loops (the sample, the memory look, the idle close) ended when the
test ends, so none wakes in a later test on the run's one event loop (found 2026-12-07: one woke where a later test
made `asyncio.sleep` return at once, spun there for good and hung the whole check). Fake driver, no real browser."""

import contextlib

from app.jobsearch.browser import camoufox as cf
from tests.support import page_browser_loops_that_end_with_the_block


class Driver:
    async def start(self) -> None:
        pass

    async def stop(self) -> None:
        pass

    def tab(self):
        @contextlib.asynccontextmanager
        async def one():
            yield object()
        return one()


async def test_a_page_browser_left_up_has_its_sample_memory_look_and_idle_close_ended_with_the_block():
    async with page_browser_loops_that_end_with_the_block():
        shared = cf.SharedBrowser(make=Driver, idle=3600, memory=lambda profile: None)
        async with shared.tab("jobs.example.test"):
            pass
        loops = [shared._sampler, shared._watcher, shared._timer]
        assert shared.driver is not None, "the browser is left up, as a test that never closes it leaves it"
        assert all(task is not None and not task.done() for task in loops)
    assert all(task is not None and task.cancelled() for task in loops)
