"""The shared page browser's idle time belongs to the program: the page program (go checks) lets go of the profile
about 10 s after its last tab so the engine can use it; the engine keeps its browser 300 s. Fake driver and clock."""

import asyncio

import pytest

from app import program
from app.jobsearch.browser import camoufox as cf


class Driver:
    async def start(self) -> None:
        pass

    async def stop(self) -> None:
        pass

    def tab(self):
        import contextlib

        @contextlib.asynccontextmanager
        async def one():
            yield object()
        return one()


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    monkeypatch.setattr(cf, "_shared", None)
    monkeypatch.setattr(cf, "PageDriver", Driver)
    yield
    monkeypatch.setattr(program, "PROGRAM", "all")


@pytest.mark.parametrize(("role", "seconds"), [("page", 10.0), ("engine", 300.0), ("all", 300.0)])
async def test_the_shared_browser_closes_after_its_programs_idle_time(monkeypatch, role, seconds):
    monkeypatch.setattr(program, "PROGRAM", role)
    waited = []
    real = asyncio.sleep

    async def clock(delay, *a):
        waited.append(delay)
        await real(0)

    shared = cf.shared()
    monkeypatch.setattr(cf.asyncio, "sleep", clock)
    async with shared.tab("jobs.example.test"):
        pass
    await real(0.01)
    await real(0.01)
    # the browser also sleeps between its 5-minute resource samples (2.48.0), so the idle wait is looked for, not first
    assert shared.idle == seconds and seconds in waited
    assert shared.driver is None, "closed once the idle time passed"
