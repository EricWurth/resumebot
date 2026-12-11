"""Two page loads in the shared page browser, on different sites, are at least one gap apart (the owner, 2026-11-24:
"you might double check your timings. youre moving through these pages pretty quick"; PRD 28.5b). Injected clock."""

import asyncio
import contextlib
from types import SimpleNamespace

from app.jobsearch.browser import camoufox as cf
from app.jobsearch.browser import code as bc


class Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now

    async def sleep(self, seconds):
        self.now += seconds


class Driver:
    def __init__(self):
        self.profile = None

    async def start(self):
        pass

    async def stop(self):
        pass

    @contextlib.asynccontextmanager
    async def tab(self):
        yield SimpleNamespace(url="about:blank")


def _browser(monkeypatch, gap=7.0):
    clock = Clock()
    monkeypatch.setattr(bc, "sleep", clock.sleep)
    monkeypatch.setattr(cf, "gap_seconds", lambda: gap)
    browser = cf.SharedBrowser(make=lambda *a, **k: Driver(), idle=999)
    browser.clock = clock
    return browser, clock


async def test_two_hosts_opened_back_to_back_wait_the_gap(monkeypatch):
    browser, clock = _browser(monkeypatch)
    opened = []
    for host in ("a.example.test", "b.example.test"):
        async with browser.tab(host):
            opened.append(clock.now)
    assert opened[1] - opened[0] >= 7.0


async def test_the_first_load_waits_nothing(monkeypatch):
    browser, clock = _browser(monkeypatch)
    async with browser.tab("a.example.test"):
        assert clock.now == 100.0


async def test_loads_at_the_same_moment_are_each_a_gap_apart(monkeypatch):
    browser, clock = _browser(monkeypatch)
    opened = []

    async def one(host):
        async with browser.tab(host):
            opened.append(clock.now)

    await asyncio.gather(*(one(f"{n}.example.test") for n in "abc"))
    assert [b - a for a, b in zip(opened, opened[1:], strict=False)] == [7.0, 7.0]
