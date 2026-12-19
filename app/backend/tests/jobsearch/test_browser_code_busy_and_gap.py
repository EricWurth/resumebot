"""The code worker meets a busy database and the natural gap (2.47.0; found in the 2026-12-01 code review, browser-01,
-02, -03, -05).

A finished read is kept when the database is busy for a moment: its hand-back is tried again, and if the database stays
busy the item goes back untried, never to a paid session. A try whose own write found the database busy used no try.
Every page load reserves the natural gap first. A paused connection loads nothing. The browser's own waits are not the
item's work. Every name is made up; fakes only: no browser, no network, no real waiting."""

import asyncio
import contextlib
from datetime import timedelta

import pytest

from app import db
from app.errors import Busy
from app.jobsearch.browser import camoufox as cf
from app.jobsearch.browser import code as browser_code
from app.jobsearch.browser import handback as browser_handback
from app.jobsearch.browser import items as bd
from app.jobsearch.browser import pace as bp
from app.jobsearch.browser import takeable
from app.jobsearch.fetch import light_check, time_box
from app.timeutil import aware
from tests.builders import browser_world, items
from tests.jobsearch.example_world import example_world  # noqa: F401  (the fixture)
from tests.jobsearch.test_browser_code import CAREERS, NOW, _sourced, no_browser, posting_page, shows  # noqa: F401
from tests.support import DEFAULT_OWNER as OWNER

pytestmark = pytest.mark.usefixtures(
    "the_queue_is_made_before_a_hand_out", "map_window_open", "example_world", "no_browser")

CODE = "code-test0001"


@pytest.fixture
def passed_on(monkeypatch):
    """Every pass-on to a session is recorded; a test that expects none asserts the list is empty."""
    seen: list[str] = []
    real = bd.code_pass_on

    async def spy(session, owner, sid, item_id, why, now=None):
        seen.append(why)
        return await real(session, owner, sid, item_id, why, now)

    monkeypatch.setattr(bd, "code_pass_on", spy)
    return seen


async def _read_returning(monkeypatch, got) -> None:
    async def read(job, hosts, turn):
        return got

    monkeypatch.setattr(browser_code, "read_by_code", read)


# --- browser-01: a busy database ------------------------------------------------------------------------------------


async def test_a_hand_back_that_finds_the_database_busy_once_is_tried_again_and_the_read_is_kept(
        js, monkeypatch, passed_on):
    await browser_world(extra_sites=False)
    await _sourced(1)
    await _read_returning(monkeypatch, {"result": bp.UNREADABLE, "note": "no whole text"})
    real, calls = browser_handback.hand_back, []

    async def flaky(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise Busy("the database is busy")
        return await real(*args, **kwargs)

    monkeypatch.setattr(browser_handback, "hand_back", flaky)
    assert await browser_code.code_once(OWNER, CODE, NOW) is True
    row = (await items(kind="read"))[0]
    assert len(calls) == 2 and row.tries == 1 and row.last_result == bp.UNREADABLE
    assert passed_on == []


async def test_a_hand_back_that_stays_busy_puts_the_item_back_untried_and_never_hands_it_to_a_session(
        js, monkeypatch, passed_on):
    await browser_world(extra_sites=False)
    await _sourced(1)
    await _read_returning(monkeypatch, {"result": bp.UNREADABLE, "note": "no whole text"})

    async def busy(*args, **kwargs):
        raise Busy("the database is busy")

    monkeypatch.setattr(browser_handback, "hand_back", busy)
    assert await browser_code.code_once(OWNER, CODE, NOW) is True
    row = (await items(kind="read"))[0]
    assert (row.state, row.tries, row.leased_by) == ("waiting", 0, None)
    assert aware(row.next_at) >= NOW + timedelta(seconds=browser_code.BUSY_HOLD_SECONDS)
    assert passed_on == []


async def test_a_turn_that_finds_the_database_busy_holds_the_item_a_minute_with_no_try_and_no_session(
        js, monkeypatch, passed_on):
    await browser_world(extra_sites=False)
    await _sourced(1)

    async def read(job, hosts, turn):
        await turn()
        raise AssertionError("the turn should have failed")

    async def busy_turn(*args, **kwargs):
        raise Busy("the database is busy")

    monkeypatch.setattr(browser_code, "read_by_code", read)
    monkeypatch.setattr(browser_code, "_turn", busy_turn)
    assert await browser_code.code_once(OWNER, CODE, NOW) is True
    row = (await items(kind="read"))[0]
    assert (row.state, row.tries, row.leased_by) == ("waiting", 0, None)
    assert aware(row.next_at) >= NOW + timedelta(seconds=browser_code.BUSY_HOLD_SECONDS)
    assert passed_on == []


async def test_a_hold_that_finds_the_database_busy_is_tried_again(js, monkeypatch):
    await browser_world(extra_sites=False)
    await _sourced(1)

    async def read(job, hosts, turn):
        raise browser_code.MemoryHeld("no new tab while the browser holds 4.0 GB")

    monkeypatch.setattr(browser_code, "read_by_code", read)
    real, calls = bd.code_hold, []

    async def flaky(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise Busy("the database is busy")
        return await real(*args, **kwargs)

    monkeypatch.setattr(bd, "code_hold", flaky)
    assert await browser_code.code_once(OWNER, CODE, NOW) is True
    row = (await items(kind="read"))[0]
    assert len(calls) == 2 and (row.state, row.tries) == ("waiting", 0)


async def test_a_worker_whose_turn_finds_the_database_busy_rests_briefly_and_logs_no_fault(monkeypatch, caplog):
    naps, turns = [], []

    async def once(owner, sid, now=None, only=None):
        turns.append(1)
        if len(turns) == 1:
            raise Busy("the database is busy")
        raise asyncio.CancelledError

    async def nap(seconds):
        naps.append(seconds)

    monkeypatch.setattr(browser_code, "code_once", once)
    monkeypatch.setattr(browser_code, "sleep", nap)
    caplog.set_level("INFO")
    with pytest.raises(asyncio.CancelledError):
        await browser_code.code_loop(OWNER, CODE)
    assert naps == [browser_code.BUSY_NAP_SECONDS]
    assert "failed a turn" not in caplog.text


# --- browser-02: the natural gap before every load ------------------------------------------------------------------


async def test_a_posting_page_read_reserves_the_natural_gap_before_it_is_loaded(js, monkeypatch, no_browser):  # noqa: F811
    await browser_world(extra_sites=False)
    link = CAREERS.format(n=1)
    shows(no_browser, {link: (200, posting_page())})
    waited = []

    async def nap(seconds):
        waited.append(seconds)

    monkeypatch.setattr(browser_code, "sleep", nap)
    monkeypatch.setattr(bp, "natural_gap", lambda pace, domain, rng=None: timedelta(seconds=90))
    job = browser_code.Job("i", "read", link, "northwind1.test", "Programs Director 1", False)
    async with db.session_factory()() as session:
        (await bp.group_pace(session, OWNER, job.domain)).next_page_at = NOW + timedelta(seconds=30)
        await session.commit()
    got = await browser_code._read_page(job, link, lambda: browser_code._turn(OWNER, job.domain, NOW))
    assert got is not None and got["result"] == bp.TEXT
    assert waited == [30.0], "the gap that was due was waited"
    async with db.session_factory()() as session:
        assert aware((await bp.group_pace(session, OWNER, job.domain)).next_page_at) == NOW + timedelta(seconds=120)


async def test_a_listing_pages_first_load_reserves_the_natural_gap_too(js, monkeypatch, no_browser):  # noqa: F811
    await browser_world(extra_sites=False)
    link = "https://www.board.test/jobs/view/1"
    shows(no_browser, {link: (404, "gone")})
    turns = []

    async def turn():
        turns.append(1)

    job = browser_code.Job("i", "source", link, "board.test", "Programs Director 1", False)
    monkeypatch.setattr(browser_code.browser_pace, "code_source_domains", lambda: frozenset({"board.test"}))
    await browser_code.source_by_code(job, frozenset(), turn)
    assert turns == [1], "asked once, before the page was opened"
    assert no_browser.asked == [link]


# --- browser-03: a paused connection loads nothing ------------------------------------------------------------------


async def test_a_page_is_not_loaded_while_the_connection_is_paused(monkeypatch):
    monkeypatch.setattr(light_check, "paused", lambda: True)
    with pytest.raises(browser_code.ConnectionDown):
        await browser_code._load_page("https://careers.example.test/jobs/1")


async def test_a_try_stopped_by_a_paused_connection_is_held_untried_and_never_passed_on(js, monkeypatch, passed_on):
    await browser_world(extra_sites=False)
    await _sourced(1)

    async def read(job, hosts, turn):
        raise browser_code.ConnectionDown("the app's own connection looks down")

    monkeypatch.setattr(browser_code, "read_by_code", read)
    assert await browser_code.code_once(OWNER, CODE, NOW) is True
    row = (await items(kind="read"))[0]
    assert (row.state, row.tries) == ("waiting", 0) and passed_on == []


# --- browser-05: the browser's own waits are not the item's work ---------------------------------------------------


class _Driver:
    def __init__(self) -> None:
        self.crashed = False

    async def start(self) -> None:
        pass

    async def stop(self) -> None:
        pass

    @contextlib.asynccontextmanager
    async def tab(self):
        yield object()


@pytest.fixture
def waits(monkeypatch):
    """The labels of the waits the item's box was told about."""
    labels: list[str] = []
    real = time_box.waiting

    @contextlib.asynccontextmanager
    async def spy(label, kind="other"):
        labels.append(label)
        async with real(label, kind):
            yield

    monkeypatch.setattr(time_box, "waiting", spy)
    return labels


async def test_the_wait_for_a_sites_one_tab_and_for_the_load_gap_are_waits_the_box_does_not_count(waits):
    shared = cf.SharedBrowser(make=_Driver, idle=3600)
    async with shared.tab("jobs.example.test"):
        pass
    assert any("one tab" in label for label in waits) and any("gap between loads" in label for label in waits)
    await shared.close()


async def test_a_drain_wait_is_a_wait_the_box_does_not_count_and_is_bounded_for_a_code_worker(waits, monkeypatch):
    monkeypatch.setattr(cf, "DRAIN_LOOK_SECONDS", 0.0)
    shared = cf.SharedBrowser(make=_Driver, idle=3600, memory=lambda profile: None)
    async with shared.tab("jobs.example.test"):
        shared._over = True  # over its memory, with a read still holding it (an age alone no longer drains, 2.57.3)
        token = cf.drain_wait.set(0.5)  # well over a tick of the clock and a busy machine: the wait is begun
        try:
            with pytest.raises(browser_code.MemoryHeld):
                async with shared.tab("other.example.test"):
                    pass
        finally:
            cf.drain_wait.reset(token)
    assert any("start again" in label for label in waits)
    await shared.close()


async def test_a_read_that_cannot_start_because_the_browser_is_draining_is_held_at_once(waits, monkeypatch):
    shared = cf.SharedBrowser(make=_Driver, idle=3600, memory=lambda profile: None)
    async with shared.tab("jobs.example.test"):
        shared._over = True  # over its memory (an age alone no longer drains, 2.57.3)
        token = cf.drain_wait.set(0.0)  # what a code worker sets (`code._read_in_tab`)
        try:
            with pytest.raises(browser_code.MemoryHeld):
                async with shared.tab("other.example.test"):
                    pass
        finally:
            cf.drain_wait.reset(token)
    assert not any("start again" in label for label in waits)  # no wait was spent
    await shared.close()


# --- 2.53.0: a held item waits for its pace turn ---------------------------------------------------------------------


async def _read_item_after_a_turn_that_ran_out_of_wall(monkeypatch, gap: float):
    """One read item whose page turn was reserved `gap` seconds ahead (it fit the wall at the call) and whose sleep ran
    into the wall. The page is never loaded."""
    await browser_world(extra_sites=False)
    await _sourced(1)
    loaded: list[str] = []

    async def reserved(session, owner, domain, now, rng=None, wall_left=None):
        return gap

    async def sleeps_on(seconds):
        await asyncio.sleep(3600)  # the wall (set tiny below) ends it

    async def open_page(url):
        loaded.append(url)
        raise AssertionError("no page may be loaded")

    monkeypatch.setattr(bd, "page_turn", reserved)
    monkeypatch.setattr(browser_code, "sleep", sleeps_on)
    monkeypatch.setattr(browser_code, "open_page", open_page)
    monkeypatch.setattr(browser_code, "CODE_WALL_SECONDS", 0.05)
    assert await browser_code.code_once(OWNER, CODE, NOW) is True
    return (await items(kind="read"))[0], loaded


async def test_an_item_whose_turn_ran_out_of_wall_is_held_to_the_reserved_time_not_a_flat_two_minutes(
        js, monkeypatch, passed_on):
    """Old: held 120 s and offered again, 21 times in a night for a 1,144 s gap. New: held to the turn it reserved
    (PRD 28.5c). The 0.05 s wall is real time; the sleep it cuts is a stand-in."""
    row, loaded = await _read_item_after_a_turn_that_ran_out_of_wall(monkeypatch, 1144.0)
    assert (row.state, row.tries, row.leased_by) == ("waiting", 0, None)
    assert aware(row.next_at) >= NOW + timedelta(seconds=1144)
    assert loaded == [] and passed_on == []
    async with db.session_factory()() as session:
        taker = takeable.Taker.code(OWNER)
        soon = NOW + timedelta(seconds=600)
        assert [r for r, at in await takeable.ask(session, taker, soon) if at <= soon] == []


async def test_a_turn_that_ran_out_of_wall_is_held_at_least_the_old_two_minutes(js, monkeypatch, passed_on):
    row, _ = await _read_item_after_a_turn_that_ran_out_of_wall(monkeypatch, 10.0)
    assert aware(row.next_at) >= NOW + timedelta(seconds=browser_code.groups.PAGE_TURN_WAIT)


async def test_an_item_settled_unreadable_minutes_ago_is_not_taken_again(js, monkeypatch):
    """Old behaviour is whatever the night's log showed (8 items re-taken 2 to 20 minutes after 'unreadable'); the
    owner's retry hours are the single clock."""
    from tests.support import save_settings

    await browser_world(extra_sites=False)
    await save_settings(OWNER, unreadable_retry_hours=1)
    await _sourced(1)
    await _read_returning(monkeypatch, {"result": "unreadable", "note": "only a preview shows"})
    assert await browser_code.code_once(OWNER, CODE, NOW) is True
    first = (await items(kind="read"))[0]
    assert first.state == "waiting" and aware(first.next_at) >= NOW + timedelta(hours=1)
    soon = NOW + timedelta(minutes=5)
    async with db.session_factory()() as session:
        assert await bd.code_take(session, OWNER, CODE, soon) is None


# --- 2.54.2: a browser over its memory limit is due at once, with no read asking to join ---


async def test_a_browser_over_its_memory_refuses_joins_and_restarts_when_the_read_in_flight_ends(monkeypatch):
    monkeypatch.setattr(cf, "MEMORY_LOOK_SECONDS", 0.01)
    monkeypatch.setattr(cf, "DRAIN_LOOK_SECONDS", 0.01)
    used = {"bytes": 1}
    made: list[_Driver] = []

    def make():
        made.append(_Driver())
        return made[-1]

    shared = cf.SharedBrowser(make=make, idle=3600, memory=lambda profile: used["bytes"])
    async with shared.tab("jobs.example.test"):
        used["bytes"] = cf.MEMORY_LIMIT_BYTES + 1  # crossed while the read is under way, nothing asked to join
        for _ in range(1000):
            if shared._over:
                break
            await asyncio.sleep(0.02)  # longer than a tick of the Windows clock (16 ms): a shorter one returns at once
        assert shared._over  # known without a join
        joined = asyncio.ensure_future(shared._enter())
        await asyncio.sleep(0.1)
        assert not joined.done() and len(made) == 1  # it waits for the fresh browser; the read in flight is not ended
    driver = await asyncio.wait_for(joined, 30)
    used["bytes"] = 1
    assert driver is made[1] and len(made) == 2
    await shared.close()


# --- 2.54.4: a drained code item waits for the restart and takes no page-gap slot -------------------------------------


async def test_a_drained_code_item_is_turned_away_before_it_reserves_a_page_gap_slot(monkeypatch):
    shared = cf.SharedBrowser(make=_Driver, idle=3600, memory=lambda profile: None)
    async with shared.tab("jobs.example.test"):
        shared._over = True  # over its memory (an age alone no longer drains, 2.57.3)
        slot = shared._next_load_at
        token = cf.drain_wait.set(0.0)
        try:
            with pytest.raises(browser_code.DrainHeld):
                async with shared.tab("other.example.test"):
                    pass
        finally:
            cf.drain_wait.reset(token)
        assert shared._next_load_at == slot  # no slot was taken
    await shared.close()


async def test_a_turned_away_item_waits_for_the_restart_which_comes_when_the_last_read_lets_go(monkeypatch):
    shared = cf.SharedBrowser(make=_Driver, idle=3600, memory=lambda profile: None)
    waiter = None
    async with shared.tab("jobs.example.test"):
        shared._over = True  # over its memory (an age alone no longer drains, 2.57.3)
        assert shared.draining()
        waiter = asyncio.create_task(shared.until_restart(60.0))
        await asyncio.sleep(0)
        assert not waiter.done()
    assert await waiter is True and shared.driver is None  # the browser was started again, with no read asking
    await shared.close()


async def test_a_wait_for_the_restart_ends_at_its_bound(monkeypatch):
    shared = cf.SharedBrowser(make=_Driver, idle=3600, memory=lambda profile: None)
    async with shared.tab("jobs.example.test"):
        shared._over = True  # over its memory (an age alone no longer drains, 2.57.3)
        assert await shared.until_restart(0.01) is False
    await shared.close()


async def test_a_code_item_turned_away_by_the_restart_waits_for_it_and_uses_no_try(js, monkeypatch, passed_on):
    await browser_world(extra_sites=False)
    await _sourced(1)
    waited: list[float] = []

    class _Shared:
        async def until_restart(self, bound):
            waited.append(bound)
            return True

    async def read(job, hosts, turn):
        raise browser_code.DrainHeld("the page browser is waiting to start again")

    monkeypatch.setattr(browser_code, "read_by_code", read)
    monkeypatch.setattr(cf, "shared", lambda: _Shared())
    assert await browser_code.code_once(OWNER, CODE, NOW) is True
    row = (await items(kind="read"))[0]
    assert (row.state, row.tries) == ("waiting", 0) and passed_on == []
    assert waited == [browser_code.RESTART_WAIT_SECONDS]


# --- 2.57.3: an age alone does not drain; a memory drain is never given up ---


async def test_a_memory_drain_is_never_given_up(monkeypatch):
    shared = cf.SharedBrowser(make=_Driver, idle=3600, memory=lambda profile: None)
    await shared._enter()  # a read holds the browser
    shared._over = True
    assert shared._review_drain(1000.0) == ("its memory is over the limit", False)
    assert shared._review_drain(1000.0 + 6000.0) == ("its memory is over the limit", False)
    shared.users = 0
