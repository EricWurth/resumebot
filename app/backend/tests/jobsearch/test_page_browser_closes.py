"""The page browser closes when no read needs it, and its Playwright driver goes with it (2026-11-25: the window was
open after 07:00 and the driver's node process outlived the window). Fakes only: no browser, no process."""

import asyncio
import logging
from types import SimpleNamespace

from app.jobsearch.browser import camoufox as cf
from app.jobsearch.browser import session_tools as st

URL = "https://careers.example.test/jobs"


class Proc:
    def __init__(self, returncode=None):
        self.returncode, self.pid, self.killed = returncode, 4242, False

    def kill(self):
        self.killed, self.returncode = True, -9


def _launch(proc, hang=False, fail=False):
    class Launched:
        _connection = SimpleNamespace(_transport=SimpleNamespace(_proc=proc))

        async def __aenter__(self):
            return SimpleNamespace(pages=[])

        async def __aexit__(self, *exc):
            if hang:
                await asyncio.sleep(60)
            if fail:
                raise RuntimeError("driver pipe broke")

    return Launched()


async def _stopped(tmp_path, monkeypatch, proc, caplog, **how):
    monkeypatch.setattr(cf, "CLOSE_SECONDS", 0.05)
    killed: list[int] = []
    monkeypatch.setattr(cf, "_kill_tree", killed.append)
    driver = cf.PageDriver(tmp_path / cf.PROFILE_FOLDER)
    driver.launch = lambda: _launch(proc, **how)
    with caplog.at_level(logging.INFO, logger=cf.log.name):
        await driver.start()
        caplog.clear()  # the start writes a line of its own; only the close's lines are judged here
        await driver.stop()
    lines = [r.getMessage() for r in caplog.records if r.name == cf.log.name and r.levelno == logging.INFO]
    return killed, lines


async def test_a_close_that_hangs_ends_the_driver_and_says_so(tmp_path, monkeypatch, caplog):
    proc = Proc()
    killed, lines = await _stopped(tmp_path, monkeypatch, proc, caplog, hang=True)
    assert killed == [4242] and len(lines) == 1
    assert "did not close within" in lines[0] and "driver process was still running" in lines[0]


async def test_a_close_that_fails_ends_the_driver_and_says_so(tmp_path, monkeypatch, caplog):
    killed, lines = await _stopped(tmp_path, monkeypatch, Proc(), caplog, fail=True)
    assert killed == [4242] and len(lines) == 1 and "did not close cleanly" in lines[0]


async def test_a_clean_close_writes_one_line_and_leaves_an_ended_driver_alone(tmp_path, monkeypatch, caplog):
    killed, lines = await _stopped(tmp_path, monkeypatch, Proc(returncode=0), caplog)
    assert killed == [] and len(lines) == 1 and lines[0].startswith("the page browser closed")


async def test_a_clean_close_that_left_the_driver_running_ends_it(tmp_path, monkeypatch, caplog):
    killed, lines = await _stopped(tmp_path, monkeypatch, Proc(), caplog)
    assert killed == [4242] and "driver process" in lines[0]


async def test_a_session_that_stops_without_closing_its_page_does_not_keep_the_browser_open(monkeypatch):
    class Driver:
        crashed = False

        def __init__(self):
            self.stopped = False

        @staticmethod
        def tab():
            class Ctx:
                async def __aenter__(self):
                    return SimpleNamespace(url=URL)

                async def __aexit__(self, *exc):
                    return False

            return Ctx()

        async def start(self):
            pass

        async def stop(self):
            self.stopped = True

    driver = Driver()
    box = cf.SharedBrowser(make=lambda: driver, idle=0.01)
    monkeypatch.setattr(st, "shared", lambda: box)
    monkeypatch.setattr(st, "WATCH_SECONDS", 0.01)
    monkeypatch.setattr(st, "IDLE_SECONDS", 0.03)
    monkeypatch.setattr(cf, "gap_seconds", lambda: 0.0)
    stack = __import__("contextlib").AsyncExitStack()
    got = await stack.enter_async_context(box.tab("careers.example.test"))
    st._held["s"] = st.Held(stack, got[0], got[1], "careers.example.test")
    st._arm_watch()
    try:
        for _ in range(100):
            if driver.stopped:
                break
            await asyncio.sleep(0.02)
        assert not st._held and driver.stopped and box.driver is None
    finally:
        st._held.clear()
