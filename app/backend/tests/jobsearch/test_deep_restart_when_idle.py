"""2.57.3: the page browser's age restart does not hold new work. A browser past its age alone keeps taking reads and
restarts at the first moment no read holds it; one over its memory still turns reads away while it waits
(docs/PRD.md 28.5pa). Fakes only: no real browser."""

import asyncio
import contextlib

from app.jobsearch.browser import camoufox as cf


class _Driver:
    def __init__(self) -> None:
        self.crashed = False
        self.stopped = False

    async def start(self) -> None:
        pass

    async def stop(self) -> None:
        self.stopped = True

    @contextlib.asynccontextmanager
    async def tab(self):
        yield object()


async def _held_and_aged(monkeypatch):
    shared = cf.SharedBrowser(make=_Driver, idle=3600, memory=lambda profile: None)
    first = await shared._enter()  # a read holds the browser
    monkeypatch.setattr(cf, "MAX_AGE_SECONDS", 0.0)  # past its age while that read is still under way
    return shared, first


async def test_an_age_restart_due_while_a_read_is_in_flight_refuses_no_new_read(monkeypatch):
    shared, first = await _held_and_aged(monkeypatch)
    assert shared.draining() is False
    token = cf.drain_wait.set(0.0)  # what a code worker sets: turned away at once if draining
    try:
        async with shared.tab("other.example.test"):
            assert shared.driver is first  # it joined the same browser
    finally:
        cf.drain_wait.reset(token)
    assert not first.stopped
    await shared._leave(first)
    await shared.close()


async def test_an_age_restart_is_made_when_no_read_holds_the_browser(monkeypatch):
    shared, first = await _held_and_aged(monkeypatch)
    async with shared.tab("other.example.test"):
        pass
    assert not first.stopped  # the first read still holds it
    await shared._leave(first)  # the last read lets go
    assert first.stopped and shared.driver is None
    await shared.close()


async def test_a_memory_restart_still_refuses_new_reads_while_it_waits(monkeypatch):
    shared, first = await _held_and_aged(monkeypatch)
    shared._over = True
    assert shared.draining() is True
    token = cf.drain_wait.set(0.0)
    try:
        raised = False
        try:
            async with shared.tab("other.example.test"):
                pass
        except Exception as exc:
            raised = type(exc).__name__ in {"DrainHeld", "MemoryHeld"}
        assert raised
    finally:
        cf.drain_wait.reset(token)
    assert not first.stopped
    await shared._leave(first)
    assert first.stopped
    await asyncio.sleep(0)
    await shared.close()
