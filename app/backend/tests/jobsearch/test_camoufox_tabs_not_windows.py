"""The page browser keeps one window of tabs, shows no crash page and restarts when it grows (the owner, 2026-11-21:
"you're opening new WINDOWS on literally everything", 28 "Tab crash reporter" windows in one browser, and the PC at
its memory commit limit with that browser holding 13.9 GB). Fake Playwright objects: no browser."""

import asyncio
import contextlib
import logging
from types import SimpleNamespace

import pytest

from app.jobsearch.browser import camoufox as cf
from app.jobsearch.browser import code as bc
from tests.jobsearch import camoufox_fakes
from tests.jobsearch.camoufox_fakes import Context, Driver, Tab, _driver, _one

clock = camoufox_fakes.clock  # the fixture, shared



def test_the_launch_passes_the_tab_and_crash_prefs_and_the_crash_reporter_env(monkeypatch, tmp_path):
    given = {}

    class AsyncCamoufox:
        def __init__(self, **options):
            given.update(options)

    fake = {"camoufox.async_api": SimpleNamespace(AsyncCamoufox=AsyncCamoufox),
            "camoufox.fingerprints": SimpleNamespace(get_random_preset=lambda **o: {"os": "fixed"})}
    monkeypatch.setattr(cf.importlib, "import_module", lambda name: fake[name])
    monkeypatch.setattr(cf.egress.settings, "egress_proxy", "")
    cf.launcher(tmp_path / cf.PROFILE_FOLDER)
    prefs = given["firefox_user_prefs"]
    assert prefs["browser.link.open_newwindow"] == 3 and prefs["browser.link.open_newwindow.restriction"] == 0
    assert prefs["browser.tabs.closeWindowWithLastTab"] is False
    assert prefs["browser.tabs.crashReporting.sendReport"] is False
    assert prefs["media.volume_scale"] == "0.0"  # every tab is muted (the owner, 2026-12-02)
    assert prefs["dom.ipc.processCount"] <= 2 and prefs["browser.sessionstore.max_tabs_undo"] == 0
    # the reporter stays on so a crash writes a minidump; it shows no window and sends nothing (NO_REPORT)
    assert "MOZ_CRASHREPORTER_DISABLE" not in cf.BROWSER_ENV and given["env"]["MOZ_CRASHREPORTER_NO_REPORT"] == "1"


async def test_every_read_is_a_tab_of_the_one_window_and_the_anchor_tab_is_never_closed(tmp_path):
    context = Context()
    anchor = context.pages[0]
    driver = _driver(tmp_path, context)
    for _ in range(3):
        async with driver.tab() as tab:
            assert tab is not anchor and tab.opened_from is anchor and len(context.pages) == 2
        assert tab.closed and tab.stopped, "its load is stopped, then the read's tab is closed"
    assert context.pages == [anchor] and not anchor.closed and context.new_windows == 0


async def test_two_reads_at_once_each_have_a_tab_and_leave_only_the_anchor(tmp_path):
    context = Context()
    driver = _driver(tmp_path, context)
    async with driver.tab() as one, driver.tab() as two:
        assert one is not two and len(context.pages) == 3
    assert len(context.pages) == 1 and context.new_windows == 0


async def test_a_crashed_tab_is_closed_and_its_read_is_an_unavailable_browser(tmp_path):
    context = Context()
    driver = _driver(tmp_path, context)
    with pytest.raises(bc.BrowserUnavailable, match="crashed"):
        async with driver.tab() as tab:
            tab.handlers["crash"]()
            await asyncio.sleep(0)
            await asyncio.sleep(0)
    assert tab.closed and len(context.pages) == 1, "the window keeps its one anchor tab, no crash page"


# --- restart when the browser grows -------------------------------------------------------------------------------



async def test_a_browser_over_its_memory_is_restarted_between_reads_never_during_one(clock):
    # Edited on purpose (PRD 28.20, memory looked at again while draining): the latch used to hold until restart;
    # a browser under 0.8 of the limit is now kept (next test), so this one falls only to between 0.8 and 1.0.
    size = {"now": cf.MEMORY_LIMIT_BYTES + 1}
    browser = cf.SharedBrowser(make=Driver, idle=60, memory=lambda profile: size["now"])
    async with browser.tab("a.example") as (first, _):
        reading = asyncio.create_task(_one(browser))  # joins while the first read is under way: must wait
        await asyncio.sleep(0.05)
        assert not reading.done() and not first.stopped and len(Driver.made) == 1
        size["now"] = int(cf.MEMORY_LIMIT_BYTES * 0.9)  # under the limit, not under the clearing mark
        await asyncio.sleep(0.05)
        assert not reading.done() and not first.stopped
    second, _ = await asyncio.wait_for(reading, 30)
    assert first.stopped and second is not first and len(Driver.made) == 2, "restarted once the read had ended"
    await browser.close()


async def test_a_browser_that_falls_under_the_clearing_mark_while_draining_keeps_its_driver(clock):
    size = {"now": cf.MEMORY_LIMIT_BYTES + 1}
    browser = cf.SharedBrowser(make=Driver, idle=60, memory=lambda profile: size["now"])
    async with browser.tab("a.example") as (first, _):
        reading = asyncio.create_task(_one(browser))
        await asyncio.sleep(0.05)
        assert not reading.done(), "over the limit: the joiner waits"
        size["now"] = int(cf.MEMORY_LIMIT_BYTES * 0.5)
        second, _ = await asyncio.wait_for(reading, 30)  # looked at again while the first read still holds its tab
        assert second is first and len(Driver.made) == 1 and not first.stopped
        assert browser.driver.last_memory == size["now"]
    await browser.close()


async def test_a_browser_whose_memory_becomes_unknown_while_draining_keeps_draining(clock):
    size = {"now": cf.MEMORY_LIMIT_BYTES + 1}
    browser = cf.SharedBrowser(make=Driver, idle=60, memory=lambda profile: size["now"])
    async with browser.tab("a.example") as (first, _):
        reading = asyncio.create_task(_one(browser))
        await asyncio.sleep(0.03)
        size["now"] = None
        await asyncio.sleep(0.05)
        assert not reading.done() and not first.stopped, "unknown memory never clears the drain"
    await asyncio.wait_for(reading, 30)
    assert first.stopped, "and the drain that completes still restarts the browser"
    await browser.close()


class StopFails(Driver):
    async def stop(self):
        self.stopped = True
        if not Driver.made or self is Driver.made[0]:  # only the first browser fails; the fresh one closes cleanly
            raise RuntimeError("the browser would not stop")


async def test_a_restart_that_fails_as_the_last_read_leaves_does_not_fail_that_read(clock):
    size = {"now": cf.MEMORY_LIMIT_BYTES + 1}
    browser = cf.SharedBrowser(make=StopFails, idle=60, memory=lambda profile: size["now"])
    async with browser.tab("a.example") as (first, _):
        reading = asyncio.create_task(_one(browser))
        await asyncio.sleep(0.05)
        assert not reading.done()
    # leaving the tab raised nothing; the waiting read got a fresh browser
    assert first.stopped
    second, _ = await asyncio.wait_for(reading, 30)
    assert second is not first and len(Driver.made) == 2
    await browser.close()


async def test_a_browser_under_its_memory_or_whose_memory_is_unknown_is_not_restarted(clock):
    for size in (cf.MEMORY_LIMIT_BYTES, None):
        Driver.made = []
        browser = cf.SharedBrowser(make=Driver, idle=60, memory=lambda profile, size=size: size)
        for _ in range(3):
            async with browser.tab("a.example"):
                pass
        assert len(Driver.made) == 1 and not Driver.made[0].stopped
        await browser.close()


def test_the_browsers_memory_is_its_process_on_the_profile_and_all_its_children():
    rows = [(1, 0, 100, "other.exe"), (2, 0, 10, "camoufox.exe -profile /d/page-profile -juggler-pipe"),
            (3, 2, 20, "camoufox.exe -contentproc"), (4, 3, 30, "camoufox.exe -contentproc"),
            (5, 0, 500, "camoufox.exe -profile /d/board-profile")]
    assert cf.tree_bytes(rows, "/d/page-profile") == 60
    assert cf.tree_bytes(rows, "/d/none") is None


# --- a crash is the page's failure; the browser is started again; strays are closed ---------------------------------


async def test_a_read_that_dies_with_its_crashed_tab_is_the_pages_crash_not_a_browser_that_is_gone(tmp_path):
    driver = _driver(tmp_path, Context())
    with pytest.raises(bc.PageCrashed):
        async with driver.tab() as tab:
            tab.handlers["crash"]()
            raise RuntimeError("Target crashed")
    with pytest.raises(bc.PageCrashed):  # and a read that ends cleanly after the crash says the same
        async with driver.tab() as tab:
            tab.handlers["crash"]()


async def test_a_browser_with_a_crashed_tab_is_started_again_at_once_and_does_not_wait_for_held_tabs(clock, caplog):
    # Changed on purpose (PRD 28.19, the root-cause verdict item 7): the next read used to wait, up to its 120
    # second limit, for every tab held on the crashed browser to be given back; it now abandons them and starts the new
    # browser at once.
    browser = cf.SharedBrowser(make=Driver, idle=60, memory=lambda profile: None)
    caplog.set_level(logging.WARNING)
    async with browser.tab("a.example") as (first, _):
        first.crashed = True  # what `PageDriver._crash` sets
        second, _ = await asyncio.wait_for(_one(browser), 2)
        assert first.stopped and second is not first and len(Driver.made) == 2
    assert browser.users == 0, "the abandoned read's leave does not count on the new one"
    assert any("reason: a tab crashed" in r.getMessage() for r in caplog.records), "each restart says why"
    await browser.close()


async def test_a_tab_that_is_neither_the_anchor_nor_in_use_is_closed_between_reads_and_the_count_is_logged(
        tmp_path, caplog):
    context = Context()
    anchor = context.pages[0]
    driver = _driver(tmp_path, context)
    driver._anchor = anchor
    stray_a, stray_b = context.add(Tab("https://x.test/")), context.add(Tab("https://y.test/"))
    async with driver.tab() as held:
        assert await driver.sweep() == 2, "the held tab is left alone"
        assert not held.closed
    assert stray_a.closed and stray_b.closed and not anchor.closed
    assert context.pages == [anchor]
    assert await driver.sweep() == 0


async def test_the_shared_browser_sweeps_strays_before_a_read_when_no_read_is_under_way(clock):
    swept = []

    class Sweeping(Driver):
        async def sweep(self):
            swept.append(self)
            return 0

    browser = cf.SharedBrowser(make=Sweeping, idle=60, memory=lambda profile: None)
    async with browser.tab("a.example"):
        pass
    async with browser.tab("a.example"):
        pass
    assert len(swept) == 1, "swept on the second entry (the first started the browser), with no read in flight"
    await browser.close()


async def test_a_target_crashed_error_before_the_crash_event_is_the_pages_crash_and_restarts_the_browser(tmp_path):
    driver = _driver(tmp_path, Context())
    with pytest.raises(bc.PageCrashed):
        async with driver.tab():
            raise bc.BrowserUnavailable("the page could not be asked: Page.evaluate: Target crashed")
    assert driver.crashed


@pytest.mark.parametrize("message", [
    "Page.goto: Target page, context or browser has been closed",
    "Navigation failed because page was closed!",
    "Page.goto: Page crashed",  # seen in the live log, 2026-11-21
])
async def test_a_closed_target_error_the_driver_did_not_cause_is_the_pages_crash(tmp_path, message):
    driver = _driver(tmp_path, Context())
    with pytest.raises(bc.PageCrashed):
        async with driver.tab():
            raise RuntimeError(message)
    assert driver.crashed


async def test_a_read_stopped_by_the_drivers_own_stop_is_not_a_crash(tmp_path):
    driver = _driver(tmp_path, Context())
    with pytest.raises(RuntimeError, match="closed"):
        async with driver.tab():
            await driver.stop()
            raise RuntimeError("Page.goto: Target page, context or browser has been closed")
    assert not driver.crashed


async def test_an_error_in_a_shared_read_reaches_the_drivers_tab_so_a_dead_tab_is_the_pages_crash(clock):
    # Found 2026-11-22: the shared browser closed the driver's tab context with no error, so the driver never saw the
    # read's "Target crashed" and the read failed as a plain page fault, which a crash counter does not know.
    class Converting(Driver):
        def tab(self):
            @contextlib.asynccontextmanager
            async def one():
                try:
                    yield object()
                except bc.BrowserUnavailable as exc:
                    raise bc.PageCrashed("a tab of the page browser crashed") from exc
            return one()

    browser = cf.SharedBrowser(make=Converting, idle=60, memory=lambda profile: None)
    with pytest.raises(bc.PageCrashed):
        async with browser.tab("a.example"):
            raise bc.BrowserUnavailable("the page could not be asked: Page.evaluate: Target crashed")
    assert browser.users == 0
    await browser.close()


def test_the_page_browsers_limits_are_three_gigabytes_thirty_seconds_and_sixty_minutes():
    """R-BRW-14 (the owner, 2026-11-21): the restart limits are the program's, as measured."""
    assert cf.MEMORY_LIMIT_BYTES == 3 * 1024 ** 3
    assert cf.MEMORY_LOOK_SECONDS == 30.0
    assert cf.MAX_AGE_SECONDS == 3600.0
