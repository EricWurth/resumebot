# ruff: noqa: F811  (the door and slept fixtures are imported)
"""A browser session's lifeline calls (`browser.next_item`, `browser.heartbeat`) wait for the write turn up to the
background wait and, still busy, answer a plain "busy, call again" that costs the posting no try (2026-12-06: four
sessions gave up or looped on a busy answer). Every name is made up."""

import asyncio

import pytest
from sqlalchemy import text

from app import db
from app.jobsearch.browser import handback as browser_handback
from app.jobsearch.browser import items as bd
from app.jobsearch.browser import mcp as browser_mcp
from app.jobsearch.browser.mcp import _patiently
from tests.jobsearch.test_browser_door import door, slept  # noqa: F401  (the fixtures)


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch):
    c = Clock()

    async def pause(seconds):
        c.now += seconds

    monkeypatch.setattr(browser_mcp, "sleep", pause)
    return c


async def test_a_busy_next_item_is_tried_again_and_answered_when_the_turn_comes(js, door, clock, monkeypatch):
    calls = []

    async def next_item(session, owner):
        calls.append(clock.now)
        if len(calls) < 4:
            raise db.Busy()
        return {"ok": True, "stop": True, "why": "nothing", "next": "stop"}

    monkeypatch.setattr(bd, "next_item", next_item)
    reply = await browser_mcp.browser_next_item(door)
    assert reply["stop"] is True and len(calls) == 4


async def test_a_next_item_busy_for_the_whole_wait_is_told_to_wait_and_call_again(js, door, clock, monkeypatch):
    async def next_item(session, owner):
        raise db.Busy()

    monkeypatch.setattr(bd, "next_item", next_item)
    reply = await browser_mcp.browser_next_item(door)
    assert reply["ok"] is True and reply["busy"] is True and reply["wait_seconds"] == browser_mcp.BUSY_WAIT_SECONDS
    assert clock.now >= browser_mcp.PATIENCE_SECONDS - browser_mcp.BUSY_PAUSE_SECONDS, "it waited the full 20 s first"
    assert "browser.next_item" in reply["next"] and "3 times" in reply["next"]


async def test_a_heartbeat_busy_for_the_whole_wait_is_told_busy_and_keeps_what_is_owed(js, door, clock, monkeypatch):
    from datetime import timedelta

    from app.timeutil import utc_now

    async def heartbeat(session, owner):
        raise db.Busy()

    monkeypatch.setattr(bd, "heartbeat", heartbeat)
    sid = door.headers["x-session-id"]
    owed = utc_now() + timedelta(seconds=60)
    browser_mcp._owed[sid] = owed
    try:
        async def touch(session, owner):
            raise db.Busy()

        monkeypatch.setattr(browser_mcp.browser_leases, "touch", touch)
        reply = await browser_mcp.browser_heartbeat(door)
        assert reply["busy"] is True and "browser.heartbeat" in reply["next"]
        assert browser_mcp._owed.get(sid) == owed, "the pace still owed is not lost to a busy answer"
    finally:
        browser_mcp._owed.pop(sid, None)


async def test_a_heartbeat_that_finds_the_write_turn_held_waits_for_it_and_goes_through(js, door, clock, monkeypatch):
    """The turn is really held by another call for the first tries; the lifeline call is answered once it is free."""
    monkeypatch.setattr(db, "LIFELINE_LOCK_TIMEOUT_MS", 50)
    held, tries = asyncio.Event(), []
    real = bd.heartbeat

    async def heartbeat(session, owner):
        tries.append(1)
        if len(tries) == 3:
            release.set()  # the holder lets go before the third try begins
            await asyncio.sleep(0.05)
        return await real(session, owner)

    release = asyncio.Event()
    monkeypatch.setattr(bd, "heartbeat", heartbeat)

    async def holder():
        async with db.session_factory()() as session:
            await session.execute(text("select 1"))  # a writer's session: it takes the turn
            held.set()
            await asyncio.wait_for(release.wait(), 30)
            await session.commit()

    async def beat():
        await held.wait()
        return await browser_mcp.browser_heartbeat(door)

    _, reply = await asyncio.gather(holder(), asyncio.wait_for(beat(), 10))
    assert reply.get("busy") is not True and len(tries) >= 3, reply


async def test_a_session_that_is_not_busy_is_answered_at_once(js):
    async def attempt():
        return {"ok": True}

    class S:
        async def rollback(self):
            raise AssertionError("nothing to roll back")

    assert await _patiently(S(), "browser.next_item", attempt) == {"ok": True}


async def test_a_failure_that_is_not_busy_is_raised_not_retried(js):
    async def attempt():
        raise ValueError("a bug")

    class S:
        async def rollback(self):
            raise AssertionError("not a busy answer")

    with pytest.raises(ValueError):
        await _patiently(S(), "browser.next_item", attempt)


def test_the_note_the_busy_answer_tells_a_session_to_hand_back_uses_no_try():
    assert browser_handback._NO_TAB.search(browser_mcp.BUSY_HAND_BACK_NOTE), "read as the page was never seen"
    assert browser_mcp.BUSY_HAND_BACK_NOTE in browser_mcp._busy_reply("browser.heartbeat")["next"]
    assert browser_mcp.PATIENCE_SECONDS == db.BACKGROUND_LOCK_TIMEOUT_MS / 1000 == 20
