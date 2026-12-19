# ruff: noqa: F811  (the door and slept fixtures are imported)
"""The code worker's and the door's pace and time, the deep review's findings 3, 7, 17, 23, 33, 38, 39 and 61. Nothing
reaches a browser or the network; every name is made up."""

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.jobsearch.browser import code as browser_code
from app.jobsearch.browser import items as browser_door
from app.jobsearch.browser import mcp as browser_mcp
from app.jobsearch.browser import pace as bp
from app.jobsearch.browser.recipes import board_search, page_run
from app.jobsearch.browser.recipes import live as recipe_live
from app.jobsearch.fetch import groups, light_check
from tests.builders import DEFAULT_OWNER, ONE, WORKER, browser_world, in_session, lease
from tests.jobsearch.example_world import example_world  # noqa: F401  (the fixture)
from tests.jobsearch.test_browser_door import door, slept  # noqa: F401  (the fixtures)

ADDRESS = f"https://www.{ONE}/jobs/1"


async def _hold_an_item() -> None:
    await browser_world(extra_sites=False)
    await lease(bp.SCAN, ONE, WORKER, datetime.now(UTC))


# --- 3: the digest's pace wait is capped like the heartbeat's --------------------------------------------------------


@pytest.mark.usefixtures("the_queue_is_made_before_a_hand_out", "map_window_open", "example_world")
async def test_a_digest_pace_past_the_hold_limit_is_answered_early_and_reserved_once(js, monkeypatch):
    await _hold_an_item()
    turns: list[str] = []

    async def page_turn(session, owner, domain, now, **kw):
        turns.append(domain)
        return 500.0

    napped: list[float] = []

    async def nap(seconds):
        napped.append(seconds)

    async def no_page(url):
        raise browser_code.BrowserUnavailable("stopped here")

    monkeypatch.setattr(browser_door, "page_turn", page_turn)
    monkeypatch.setattr(browser_code, "sleep", nap)
    monkeypatch.setattr(browser_code, "open_page", no_page)

    first = await in_session(WORKER, lambda s: browser_code.page_digest(s, DEFAULT_OWNER, ADDRESS))
    assert napped == [browser_code.HOLD_MAX], "held the limit, not 500 seconds"
    assert first["holding"] is True and first["wait_ms"] == 260_000 and "page_digest again" in first["next"]

    # the session calls again after most of the wait: the rest is waited, no second turn reserved
    soon = datetime.now(UTC) + timedelta(seconds=7)
    with pytest.raises(Exception, match="stopped here"):
        await in_session(WORKER, lambda s: browser_code.page_digest(s, DEFAULT_OWNER, ADDRESS, owed_until=soon))
    assert len(turns) == 1, "one turn reserved in all"
    assert len(napped) == 2 and 0.0 < napped[1] <= 7.0


# --- 7: no slot is spent for a page that would be held ---------------------------------------------------------------


async def test_a_turn_held_for_the_connection_reserves_no_page_slot(monkeypatch):
    async def never(*a, **k):
        raise AssertionError("a slot was reserved")

    monkeypatch.setattr(browser_door, "page_turn", never)
    monkeypatch.setattr(light_check, "paused", lambda: True)
    with pytest.raises(browser_code.ConnectionDown):
        await browser_code._turn(DEFAULT_OWNER, ONE)


async def test_a_turn_held_for_memory_reserves_no_page_slot(monkeypatch):
    async def never(*a, **k):
        raise AssertionError("a slot was reserved")

    async def no_room():
        raise browser_code.MemoryHeld("no new tab")

    monkeypatch.setattr(browser_door, "page_turn", never)
    monkeypatch.setattr(light_check, "paused", lambda: False)
    monkeypatch.setattr(browser_code, "_room_for_a_tab", no_room)
    with pytest.raises(browser_code.MemoryHeld):
        await browser_code._turn(DEFAULT_OWNER, ONE)


# --- 23: the one-tab reads take the page guards and wait outside the box ---------------------------------------------


async def test_a_one_tab_read_held_for_the_connection_never_waits_for_the_tab(monkeypatch):
    monkeypatch.setattr(light_check, "paused", lambda: True)
    async with page_run._one_tab:
        with pytest.raises(browser_code.ConnectionDown):
            async with page_run.one_tab_for(ADDRESS):
                raise AssertionError("entered")


async def test_a_one_tab_read_whose_lease_does_not_come_is_held_and_gives_the_tab_back(monkeypatch):
    import contextlib

    @contextlib.asynccontextmanager
    async def late(host):
        raise groups.TurnTimeUp("late")
        yield

    async def room():
        return None

    monkeypatch.setattr(light_check, "paused", lambda: False)
    monkeypatch.setattr(browser_code, "_room_for_a_tab", room)
    monkeypatch.setattr(groups, "page_turn_lease", late)
    with pytest.raises(browser_code.LeaseHeld):
        async with page_run.one_tab_for(ADDRESS):
            raise AssertionError("entered")
    assert not page_run._one_tab.locked()


async def test_the_wait_for_the_one_tab_is_outside_the_work_box(monkeypatch):
    import contextlib

    from app.jobsearch.fetch import time_box

    @contextlib.asynccontextmanager
    async def free(host):
        yield

    async def room():
        return None

    monkeypatch.setattr(light_check, "paused", lambda: False)
    monkeypatch.setattr(browser_code, "_room_for_a_tab", room)
    monkeypatch.setattr(groups, "page_turn_lease", free)
    await page_run._one_tab.acquire()
    asyncio.get_running_loop().call_later(0.3, page_run._one_tab.release)
    async with time_box.box(0.1):  # the box would run out in the wait if the wait counted
        async with page_run.one_tab_for(ADDRESS):
            pass
    assert not page_run._one_tab.locked()


# --- 17 and 33: the hand-back is committed before the tab closes, and the owed wait does not outlive its item --------


@pytest.mark.usefixtures("the_queue_is_made_before_a_hand_out", "map_window_open", "example_world")
async def test_a_hand_back_is_committed_before_the_tab_closes_and_clears_what_is_owed(js, door, monkeypatch):
    events: list[str] = []

    async def hand_back(session, owner, *a, **k):
        return {"ok": True}

    async def close(sid):
        events.append("close")

    from sqlalchemy.ext.asyncio import AsyncSession

    real_commit = AsyncSession.commit

    async def commit(self):
        events.append("commit")
        await real_commit(self)

    monkeypatch.setattr(AsyncSession, "commit", commit)
    monkeypatch.setattr(browser_mcp.browser_handback, "hand_back", hand_back)
    monkeypatch.setattr(browser_mcp.session_tools, "close_session", close)
    browser_mcp._owed[WORKER] = datetime.now(UTC) + timedelta(seconds=90)
    await browser_mcp.browser_hand_back(door, "item", "gone")
    assert browser_mcp._owed.get(WORKER) is None, "the next item starts with nothing owed"
    assert events.index("commit") < events.index("close"), events


# --- 38: a results page that said nothing is no word on the posting --------------------------------------------------


async def test_a_search_with_no_rows_listed_is_no_gone_word():
    assert board_search.match([], "Title", "") is None
    assert hasattr(board_search, "_Unsure")


# --- 39: the board's browser is closed under the board lock ----------------------------------------------------------


async def test_closing_the_boards_browser_waits_for_a_read_that_holds_the_lock():
    closed: list[str] = []

    class Reading:
        async def close(self):
            closed.append("closed")

    browser_code._board["session"] = Reading()
    try:
        async with browser_code._board_lock:
            closing = asyncio.create_task(browser_code.close_board_session())
            await asyncio.sleep(0.05)
            assert closed == [], "the read under the lock is not cut"
        await closing
        assert closed == ["closed"] and browser_code._board["session"] is None
    finally:
        browser_code._board["session"] = None


# --- 61: the recipe that covers the link is the one used -------------------------------------------------------------


async def test_the_page_recipe_for_a_link_is_the_newest_one_that_covers_it():
    def row(name, url):
        return SimpleNamespace(id=name, recipe={"kind": "page", "text": "div", "url": url})

    rows = [row("newer, another careers host", "https://jobs.example.test/"),
            row("covers", "https://careers.example.test/")]

    class Rows:
        def all(self):
            return rows

    class Session:
        async def scalars(self, _query):
            return Rows()

    found = await recipe_live.page_recipe_for(Session(), DEFAULT_OWNER, "https://careers.example.test/job/7")
    assert found is not None and found.id == "covers"
    assert await recipe_live.page_recipe_for(Session(), DEFAULT_OWNER, "https://shop.example.test/job/7") is None


async def test_the_door_keeps_a_digests_owed_wait_and_passes_it_back(js, door, monkeypatch):
    until = datetime.now(UTC) + timedelta(seconds=90)
    seen: list[datetime | None] = []

    async def digest(session, owner, url, owed_until=None):
        seen.append(owed_until)
        return {"ok": True, "holding": True, "owed_until": until} if owed_until is None else {"ok": True}

    async def fits(*a, **k):
        return True

    monkeypatch.setattr(browser_mcp.browser_code, "page_digest", digest)
    monkeypatch.setattr(browser_mcp.browser_door, "digest_turn_fits", fits)
    first = await browser_mcp.browser_page_digest(door, ADDRESS)
    assert "owed_until" not in first and seen == [None]
    await browser_mcp.browser_page_digest(door, ADDRESS)
    assert seen == [None, until], "the second call is told what is owed, so it reserves no turn"
    await browser_mcp.browser_page_digest(door, ADDRESS)
    assert seen[-1] is None, "an answered digest owes nothing"
    browser_mcp._owed.clear()  # the fake owes again on every first call



@pytest.mark.usefixtures("the_queue_is_made_before_a_hand_out", "map_window_open", "example_world")
async def test_a_digest_pace_wait_and_page_load_stay_silent_under_the_clients_300_seconds(js, monkeypatch):
    """B3: the pace wait (up to HOLD_MAX) and the load box together stay under the 300 seconds the client waits."""
    await _hold_an_item()

    async def page_turn(session, owner, domain, now, **kw):
        return browser_code.HOLD_MAX

    napped: list[float] = []

    async def nap(seconds):
        napped.append(seconds)

    boxes: list[float] = []
    real_timeout = asyncio.timeout

    def spy(delay):
        if delay is not None and delay > 30:
            boxes.append(delay)
        return real_timeout(delay)

    async def no_page(url):
        raise browser_code.BrowserUnavailable("stopped here")

    monkeypatch.setattr(browser_door, "page_turn", page_turn)
    monkeypatch.setattr(browser_code, "sleep", nap)
    monkeypatch.setattr(browser_code, "open_page", no_page)
    monkeypatch.setattr(asyncio, "timeout", spy)
    with pytest.raises(Exception, match="stopped here"):
        await in_session(WORKER, lambda s: browser_code.page_digest(s, DEFAULT_OWNER, ADDRESS))
    assert boxes, "the load had no time box"
    assert sum(napped) + max(boxes) <= 300
