"""An empty poll of the code-first worker takes no writer turn (`items.code_take`).

The worker polls for an item the app's code has still to try. When the read made with no turn finds nothing and no
lease has run out, there is nothing to write, so the mission's row is never locked; a lease that ran out, or an item
found, still takes the turn as before. Every name here is made up, and no test reaches the network."""

from datetime import timedelta

import pytest

from app import db
from app.jobsearch.browser import items as bd
from app.jobsearch.browser import pace as bp
from tests.builders import WORKER_B, browser_world, items, lease
from tests.jobsearch.test_browser_work import NOW, _refresh, _sourced
from tests.support import DEFAULT_OWNER as OWNER


@pytest.fixture
def locks(monkeypatch):
    taken: list[str] = []
    real = bp.lock_mission

    async def spy(session, owner):
        taken.append(owner)
        await real(session, owner)

    monkeypatch.setattr(bp, "lock_mission", spy)
    return taken


async def _take():
    async with db.session_factory()() as session:
        row = await bd.code_take(session, OWNER, "code-test0001", NOW)
        await session.commit()
        return row


async def test_no_waiting_item_and_no_expired_lease_returns_none_without_the_turn(js, locks):
    await browser_world(extra_sites=False)
    await _refresh()
    assert await _take() is None
    assert locks == []


async def test_a_waiting_item_still_takes_the_turn_and_is_leased(js, locks):
    await browser_world(extra_sites=False)
    role = await _sourced(1)
    await _refresh()
    row = await _take()
    assert row is not None and row.target == str(role)
    assert locks == [OWNER]


async def test_an_expired_lease_takes_the_turn_and_the_item_is_freed_and_taken(js, locks):
    await browser_world(extra_sites=False)
    role = await _sourced(1)
    await _refresh()
    await lease("read", str(role), WORKER_B, NOW - timedelta(minutes=30))
    row = await _take()
    assert locks == [OWNER]
    assert row is not None and row.target == str(role) and row.leased_by == "code-test0001"
    assert [i.leased_by for i in await items(kind="read", target=str(role))] == ["code-test0001"]


async def test_a_paused_mission_returns_none(js, locks):
    await browser_world(extra_sites=False, resumed=False)
    await _sourced(1)
    await _refresh()
    assert await _take() is None


async def test_a_paused_connection_leases_nothing_to_a_code_worker(js, locks, monkeypatch):
    # three sites in a row failed their ping (PRD 28.5e): reading stops, so the worker takes nothing (browser-03)
    from app.jobsearch.fetch import light_check

    await browser_world(extra_sites=False)
    await _sourced(1)
    await _refresh()

    async def still_down(fetch):
        return False

    monkeypatch.setattr(light_check, "resume", still_down)
    monkeypatch.setattr(light_check, "paused", lambda: True)
    assert await _take() is None
    assert locks == []


async def test_taking_an_item_reserves_no_gap_the_first_load_waits_for_once_only(js):
    """The first load's one gap is `page_turn`'s; the take adds none (the page was waited twice before)."""
    await browser_world(extra_sites=False)
    await _sourced(1)
    await _refresh()
    row = await _take()
    assert row is not None
    async with db.session_factory()() as session:
        assert await bd.page_turn(session, OWNER, row.domain, NOW) == 0.0


async def _orphan_world(monkeypatch=None):
    await browser_world(extra_sites=False)
    role = await _sourced(1)
    await _refresh()
    # taken 3 minutes ago by a code worker (its lease is far from run out), the only item there is
    await lease("read", str(role), "code-other0001", NOW - timedelta(minutes=3))
    bp.code_running(OWNER, True)
    return role


async def test_an_orphaned_code_lease_takes_the_turn_and_is_given_back(js, locks):
    # `leases.expire` gives back at once a code worker's lease whose worker is in no turn, so the empty-poll shortcut
    # must not skip it (it left the item leased until the minute's housekeeping tick)
    role = await _orphan_world()
    try:
        row = await _take()
    finally:
        bp.code_running(OWNER, False)
    assert locks == [OWNER]
    assert row is not None and row.target == str(role) and row.leased_by == "code-test0001"


async def test_a_code_lease_whose_worker_is_in_a_turn_is_not_an_orphan_and_takes_no_turn(js, locks):
    await _orphan_world()
    bp.code_turn("code-other0001", True)
    try:
        assert await _take() is None
    finally:
        bp.code_turn("code-other0001", False)
        bp.code_running(OWNER, False)
    assert locks == []
