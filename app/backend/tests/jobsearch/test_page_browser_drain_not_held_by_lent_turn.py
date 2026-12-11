"""A browser that is over its memory restarts between reads, once the reads under way let go of it. A visit that holds a
tab and lends the browser's one turn between two tabs (`_Turn.give`) must not be left waiting for that turn behind a
read that holds it and waits for the restart: that is a deadlock, the user is never released, and the browser stays
over its limit for hours (found 2026-12-02, one user held from 01:45 to 04:10). Fake driver, no browser, no network."""

import asyncio
import contextlib
from types import SimpleNamespace

import pytest

from app.jobsearch.browser import camoufox as cf
from app.jobsearch.browser import code as bc
from app.jobsearch.browser.recipes import page_run

GB = 1024 ** 3


class Driver:
    crashed = False
    profile = None

    async def start(self):
        pass

    async def stop(self):
        pass

    @contextlib.asynccontextmanager
    async def tab(self):
        yield SimpleNamespace(url="about:blank")


async def test_a_visit_lending_its_turn_does_not_deadlock_with_a_read_waiting_for_the_restart(monkeypatch):
    monkeypatch.setattr(cf, "DRAIN_WAIT_SECONDS", 0.2)
    monkeypatch.setattr(cf, "DRAIN_LOOK_SECONDS", 0.05)
    shared = cf.SharedBrowser(make=Driver, idle=3600, memory=lambda _profile: 4 * GB)
    monkeypatch.setattr(cf, "shared", lambda: shared)
    tab_open = asyncio.Event()
    queued = asyncio.Event()
    done: list[str] = []

    async def visit():  # `page_run.run` with a `visit`: holds the turn and a tab, lends the turn between two tabs
        async with page_run._turn_at_the_browser(SimpleNamespace(deadline=None)) as turn, shared.tab("a.example.test"):
            tab_open.set()
            await queued.wait()
            await turn.give()  # `Visit._batch`: `run.turn()` before the next tab
        done.append("visit")

    async def read():  # `page_run.read_posting`: takes the one turn, then asks the shared browser for a tab
        await tab_open.wait()
        waiting = asyncio.ensure_future(page_run._one_tab.acquire())
        queued.set()
        await waiting
        try:
            shared._looked = -1e9  # the memory is looked at now: over the limit, so the browser drains
            with pytest.raises(bc.MemoryHeld):  # the wait is bounded: the read lets go of the turn
                async with page_run._camoufox_tab("b.example.test"):
                    pass
        finally:
            page_run._one_tab.release()
        done.append("read")

    tasks = [asyncio.ensure_future(visit()), asyncio.ensure_future(read())]
    try:
        await asyncio.wait(tasks, timeout=3)
        assert sorted(done) == ["read", "visit"], f"deadlocked: only {done} finished"
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await shared.close()
