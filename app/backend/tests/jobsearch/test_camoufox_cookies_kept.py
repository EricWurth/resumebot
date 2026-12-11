"""The page browser keeps its cookies across nights (the owner, 2026-11-29: "Keep them across nights for the page
browser"; docs/PRD.md 28.19), as a person's browser does. A new night clears nothing: a banner accepted once does not
show again. Fake Playwright objects: no browser, no network."""

import asyncio
import contextlib
from datetime import UTC, datetime, timedelta

import pytest

from app import db
from app.jobsearch.browser import camoufox as cf
from app.jobsearch.fetch import groups
from tests.support import DEFAULT_OWNER as OWNER

NOW = datetime(2026, 11, 24, 7, 0, tzinfo=UTC)


class Jar:
    """A browser context's cookies, as Playwright answers `cookies` and `clear_cookies`."""

    def __init__(self):
        self.jar = [{"name": "consent", "domain": ".jobs.example.test", "value": "yes"}]
        self.cleared = 0

    async def cookies(self):
        return list(self.jar)

    async def clear_cookies(self):
        self.jar.clear()
        self.cleared += 1


class Driver:
    made: list = []

    def __init__(self):
        self.profile, self.stopped, self.crashed = "p", False, False
        self.context = Jar()
        Driver.made.append(self)

    async def start(self):
        pass

    async def stop(self):
        self.stopped = True

    def tab(self):
        @contextlib.asynccontextmanager
        async def one():
            yield object()
        return one()


@pytest.fixture
def browser(monkeypatch):
    Driver.made = []
    monkeypatch.setattr(cf, "MEMORY_LOOK_SECONDS", 0.0)
    monkeypatch.setattr(cf, "DRAIN_LOOK_SECONDS", 0.01)
    return cf.SharedBrowser(make=Driver, idle=60, memory=lambda profile: None)


async def _read(browser):
    async with browser.tab("a.example"):
        pass


async def test_a_new_night_keeps_the_page_browsers_cookies(js, browser):
    await _read(browser)
    groups._NIGHTS.clear()
    async with db.session_factory()() as session:
        await groups.begin(session, OWNER, NOW, [])
        await _read(browser)
        await groups.begin(session, OWNER, NOW + timedelta(days=1), [])
        await _read(browser)
    jar = Driver.made[0].context
    assert jar.cleared == 0 and [c["name"] for c in jar.jar] == ["consent"], "the jar is a person's: nothing clears it"
    groups._NIGHTS.clear()


def test_the_page_browser_has_no_night_clearing_left():
    assert not hasattr(cf.SharedBrowser, "begin_night") and not hasattr(cf.PageDriver, "clear_for_night")
    assert not hasattr(cf, "NIGHT_FILE")


async def test_no_restart_or_close_of_the_page_browser_clears_its_cookies(js, monkeypatch):
    """R-BRW-05 (the owner, 2026-11-29): an age restart, a memory restart, an idle close and a discard each leave the
    jar alone, and each new driver is made with no arguments (no clear-on-start flag)."""
    Driver.made = []
    monkeypatch.setattr(cf, "MEMORY_LOOK_SECONDS", 0.0)
    monkeypatch.setattr(cf, "DRAIN_LOOK_SECONDS", 0.01)
    calls, size = [], {"now": None}

    def make(*args, **kwargs):
        calls.append((args, kwargs))
        return Driver()

    browser = cf.SharedBrowser(make=make, idle=60, memory=lambda profile: size["now"])
    await _read(browser)
    browser._up_since = asyncio.get_running_loop().time() - cf.MAX_AGE_SECONDS  # an age restart
    await _read(browser)
    size["now"] = cf.MEMORY_LIMIT_BYTES + 1  # a memory restart
    await _read(browser)
    size["now"] = None
    await browser.close(only_idle=True)  # an idle close
    await _read(browser)
    await browser._discard(browser.driver)  # a discard
    await _read(browser)
    await browser.close()
    assert len(Driver.made) >= 5 and all(d.stopped or d is browser.driver for d in Driver.made)
    assert all(d.context.cleared == 0 and [c["name"] for c in d.context.jar] == ["consent"] for d in Driver.made)
    assert calls == [((), {})] * len(Driver.made)
