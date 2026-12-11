"""A page of the page browser goes through the code worker's ordinary paths, not `refused_by_code` (which is
the runbook board's own browser): a read is read in a tab of the page browser, and a record item is recorded as for a
browser host. Fake driver: no browser, no network."""

from datetime import UTC, datetime, timedelta

import pytest

from app.jobsearch.browser import camoufox as cf
from app.jobsearch.browser import code as browser_code
from app.jobsearch.browser import pace as bp
from tests.builders import browser_world, items
from tests.jobsearch.example_world import example_world  # noqa: F401  (the fixture)
from tests.jobsearch.test_browser_code import _sourced, static_page
from tests.jobsearch.test_camoufox_code_worker import FakeDriver
from tests.support import DEFAULT_OWNER as OWNER

pytestmark = pytest.mark.usefixtures("the_queue_is_made_before_a_hand_out", "example_world")

NOW = datetime(2026, 10, 9, 22, 0, tzinfo=UTC)
CODE = "code-test0001"
HOST = "careers.northwind1.test"


@pytest.fixture(autouse=True)
def camoufox_host(monkeypatch):
    FakeDriver.made, FakeDriver.pages, FakeDriver.gate = [], {}, None
    monkeypatch.setattr(cf, "_shared", cf.SharedBrowser(make=FakeDriver, idle=60))

    async def instant(seconds):
        return None

    monkeypatch.setattr(browser_code, "sleep", instant)
    yield


async def test_a_read_of_a_page_is_read_in_the_page_browser_by_the_code_worker(js):
    await browser_world(extra_sites=False)
    await _sourced(1)
    FakeDriver.pages[f"https://{HOST}/jobs/1"] = {"html": static_page()}
    bp.code_running(OWNER, True)
    assert await browser_code.code_once(OWNER, CODE, NOW) is True
    row = (await items(kind="read"))[0]
    assert (row.state, row.last_result) == ("done", "text")
    assert FakeDriver.made[0].visited == [f"https://{HOST}/jobs/1"]


async def test_a_page_that_crashed_the_browser_twice_is_settled_for_good_and_never_handed_out_again(js, monkeypatch):
    await browser_world(extra_sites=False)
    await _sourced(1)
    visits = []

    async def crash(self, tab, url, *, bodies=False):
        visits.append(url)
        raise browser_code.PageCrashed("a tab of the page browser crashed")

    monkeypatch.setattr(FakeDriver, "navigate", crash)
    bp.code_running(OWNER, True)
    assert await browser_code.code_once(OWNER, CODE, NOW) is True
    row = (await items(kind="read"))[0]
    assert (row.state, row.tries, row.last_note) == ("waiting", 1, browser_code.CRASH_NOTE)
    assert row.last_result == "unreadable"
    later = NOW + timedelta(days=3)
    assert await browser_code.code_once(OWNER, CODE, later) is True
    row = (await items(kind="read"))[0]
    assert (row.state, row.last_note) == ("stuck", "the page crashed the browser twice")
    assert await browser_code.code_once(OWNER, CODE, later + timedelta(days=3)) is False, "never handed out again"
    assert len(visits) == 2


async def test_a_wait_inside_the_items_work_is_not_counted_against_its_box(js, monkeypatch, caplog):
    """Release 2.39.0 lane G wiring: `_code_once` boxes the work with `time_box`, so a wait made inside it (the page
    gap of `_turn`, a job-system lease) does not run the box out. Real sleeps of 0.4 s against a box of 0.2 s: the box
    is an asyncio timeout on the loop's clock, so the one test keeps them."""
    import asyncio

    await browser_world(extra_sites=False)
    await _sourced(1)

    async def after_a_gap(job, hosts, turn):
        async with browser_code.time_box.waiting("a gap"):
            await asyncio.sleep(0.4)
        return None  # nothing whole came of it: not a timeout

    monkeypatch.setattr(browser_code, "read_by_code", after_a_gap)
    monkeypatch.setattr(browser_code, "CODE_SECONDS", 0.2)
    caplog.set_level("INFO")
    bp.code_running(OWNER, True)
    assert await browser_code.code_once(OWNER, CODE, NOW) is True
    assert "ran out" not in caplog.text and "took too long" not in caplog.text


async def test_a_page_gap_in_the_turn_stops_the_box_clock(js, monkeypatch):
    """`_turn`'s wait for the page gap is a `time_box` wait: a box of 0.2 s survives a gap of 0.5 s."""
    import asyncio

    async def a_gap(session, owner, domain, now):
        return 0.5

    real = asyncio.sleep

    async def sleeping(seconds):
        await real(seconds)

    monkeypatch.setattr(browser_code.browser_door, "page_turn", a_gap)
    monkeypatch.setattr(browser_code, "sleep", sleeping)
    async with browser_code.time_box.box(0.2):
        await browser_code._turn(OWNER, HOST, NOW)
