"""The page browser hands each reader its own tab, recovers at once from a crash, restarts when old, and says what it
knows at a crash (root-cause verdict, items 6 and 7 and fixes 3 to 5). Fake Playwright objects: no browser."""

import asyncio
import contextlib
import logging
import os
import time
from types import SimpleNamespace

import pytest

from app.jobsearch.browser import camoufox as cf
from tests.jobsearch import camoufox_fakes
from tests.jobsearch.camoufox_fakes import Driver, _one

clock = camoufox_fakes.clock  # the fixture, shared


class Tab:
    def __init__(self, url="about:blank"):
        self.url, self.closed, self.handlers, self.context = url, False, {}, None

    def on(self, event, handler):
        self.handlers[event] = handler

    def is_closed(self):
        return self.closed

    async def evaluate(self, expression):
        if expression.startswith("window.open"):
            await asyncio.sleep(0)  # the browser takes a moment: another caller's ask can start meanwhile
            await asyncio.sleep(0)
            self.context.open_tab()

    async def close(self):
        self.closed = True
        self.context.pages.remove(self)


class Context:
    """`expect_page` hears every page that opens while it waits, as Playwright's does (no opener is named)."""

    def __init__(self):
        self.pages: list[Tab] = []
        self.listening: list[asyncio.Future] = []
        self.add(Tab())

    def add(self, tab):
        tab.context = self
        self.pages.append(tab)
        return tab

    def open_tab(self):
        tab = self.add(Tab())
        for future in self.listening:
            if not future.done():
                future.set_result(tab)

    @contextlib.asynccontextmanager
    async def expect_page(self, timeout=None):
        future = asyncio.get_running_loop().create_future()
        self.listening.append(future)
        info = SimpleNamespace()

        async def value():
            return await future

        info.value = value()
        yield info
        self.listening.remove(future)


def _driver(tmp_path):
    driver = cf.PageDriver(tmp_path / cf.PROFILE_FOLDER)
    driver.context = Context()
    driver._anchor = driver.context.pages[0]
    return driver


async def test_two_readers_of_different_hosts_asking_at_once_get_different_tabs(tmp_path):
    driver = _driver(tmp_path)

    async def read():
        async with driver.tab() as tab:
            await asyncio.sleep(0.01)
            return tab

    one, two = await asyncio.wait_for(asyncio.gather(read(), read()), 2)
    assert one is not two




async def test_a_browser_up_an_hour_takes_new_reads_and_is_started_again_when_none_holds_it(clock, caplog):
    caplog.set_level(logging.WARNING)
    browser = cf.SharedBrowser(make=Driver, idle=60, memory=lambda profile: None)
    async with browser.tab("a.example") as (first, _):
        browser._up_since = asyncio.get_running_loop().time() - cf.MAX_AGE_SECONDS
        reading = asyncio.create_task(_one(browser))
        await asyncio.sleep(0.05)
        second, _ = await asyncio.wait_for(reading, 30)
        assert second is first and not first.stopped, "a new read joins; nothing is stopped during one (2.57.3)"
    await asyncio.sleep(0.05)
    assert first.stopped and len(Driver.made) == 1, "it is started again once no read holds it"
    assert any("it has been up 60 minutes" in r.getMessage() for r in caplog.records)
    await browser.close()


async def test_a_browser_younger_than_an_hour_is_not_restarted(clock):
    browser = cf.SharedBrowser(make=Driver, idle=60, memory=lambda profile: None)
    for _ in range(3):
        async with browser.tab("a.example"):
            pass
    assert len(Driver.made) == 1
    await browser.close()


def test_a_memory_reading_that_fails_is_logged_at_most_once_a_minute(monkeypatch, caplog, tmp_path):
    def boom(*args, **kwargs):
        raise TimeoutError("powershell took too long")

    import subprocess
    monkeypatch.setattr(subprocess, "run", boom)
    monkeypatch.setattr(cf, "_memory_failed_at", None)
    caplog.set_level(logging.WARNING)
    assert cf.browser_memory(tmp_path) is None and cf.browser_memory(tmp_path) is None
    said = [r for r in caplog.records if "memory could not be read" in r.getMessage()]
    assert len(said) == 1 and "TimeoutError" in said[0].getMessage()
    monkeypatch.setattr(cf, "_memory_failed_at", time.monotonic() - cf.MEMORY_FAIL_LOG_SECONDS - 1)
    cf.browser_memory(tmp_path)
    assert len([r for r in caplog.records if "memory could not be read" in r.getMessage()]) == 2


async def test_a_tab_crash_logs_the_host_the_time_since_goto_the_tabs_held_the_call_and_the_memory(tmp_path, caplog):
    driver = _driver(tmp_path)
    driver.last_memory = 2 * 1024 ** 3
    caplog.set_level(logging.WARNING)
    with pytest.raises(Exception, match="crashed"):
        async with driver.tab() as tab:
            driver._went[tab] = ("jobs.example.test", time.monotonic() - 5)
            with cf.running(tab, "final read (outerHTML)"):
                tab.handlers["crash"]()
    line = next(r.getMessage() for r in caplog.records if "a tab of the page browser crashed" in r.getMessage())
    assert "host=jobs.example.test" in line and "since its goto=5." in line and "tabs held=1" in line
    assert "call=final read (outerHTML)" in line and "browser memory=2.0 GB" in line


async def test_a_navigate_records_the_host_and_names_the_goto(tmp_path, monkeypatch):
    driver = _driver(tmp_path)
    seen = []

    class Page(Tab):
        async def goto(self, address, **options):
            seen.append(cf._RUNNING.get(id(self)))
            return SimpleNamespace(status=200)

    monkeypatch.setattr(cf, "SETTLE_SECONDS", 0)
    page = driver.context.add(Page())
    await driver.navigate(page, "https://jobs.example.test/x")
    assert driver._went[page][0] == "jobs.example.test" and seen == ["goto"] and id(page) not in cf._RUNNING


async def test_a_tab_crash_says_where_its_dump_is_when_one_appeared(tmp_path, caplog, monkeypatch):
    monkeypatch.setattr(cf, "DUMP_WAIT_SECONDS", 0)
    driver = _driver(tmp_path)
    folder = driver.profile / cf.DUMP_FOLDER
    folder.mkdir(parents=True)
    (folder / "old.dmp").write_bytes(b"x")
    os.utime(folder / "old.dmp", (1, 1))  # written long before the crash: not this crash's
    caplog.set_level(logging.WARNING)
    with pytest.raises(Exception, match="crashed"):
        async with driver.tab() as tab:
            (folder / "new.dmp").write_bytes(b"x")
            (folder / "new.extra").write_text("{}")
            tab.handlers["crash"]()
    await asyncio.gather(*list(driver._reports))
    said = [r.getMessage() for r in caplog.records if "crash left" in r.getMessage()]
    assert len(said) == 1 and "left a dump" in said[0] and "new." in said[0] and "old.dmp" not in said[0]


async def test_a_tab_crash_with_no_dump_says_so(tmp_path, caplog, monkeypatch):
    monkeypatch.setattr(cf, "DUMP_WAIT_SECONDS", 0)
    driver = _driver(tmp_path)
    caplog.set_level(logging.WARNING)
    with pytest.raises(Exception, match="crashed"):
        async with driver.tab() as tab:
            tab.handlers["crash"]()
    await asyncio.gather(*list(driver._reports))
    assert any("left no dump" in r.getMessage() for r in caplog.records)
