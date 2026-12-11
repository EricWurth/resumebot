"""Lease waits in the night log (the night of 2026-12-03: 9,841 of 9,961 warnings were lease waits). A queue of turns is
one counted line per group per interval, and turns that ran out of time are one summary line per group. Logging only.
Docs owed: PRD 28.5 / 28.5c note. Made-up groups, a replaced clock, no network."""

import asyncio
import logging

import pytest

from app.jobsearch.fetch import groups

GROUP = "system:noisea"


@pytest.fixture
def clock(monkeypatch, caplog):
    now = [1000.0]
    monkeypatch.setattr(groups, "now", lambda: now[0])
    caplog.set_level(logging.INFO)
    for state in (groups._ACTIVE, groups._LAST_WAITING, groups._TIMEOUTS):
        state.clear()
    yield now
    for state in (groups._ACTIVE, groups._LAST_WAITING, groups._TIMEOUTS):
        state.clear()


def said(caplog, event):
    return [r for r in caplog.records if f"{event} " in r.getMessage() or r.getMessage().endswith(event)]


async def _spin():
    for _ in range(5):
        await asyncio.sleep(0)


async def _holder(release, held):
    async with groups.site_turn(GROUP, "board-holder", groups.TURN):
        held.set()
        await release.wait()


async def _waiter(i, deadline=None):
    try:
        async with groups.site_turn(GROUP, f"board-{i}", groups.TURN, deadline=deadline):
            pass
    except groups.TurnTimeUp:
        pass


def _timers_fire():
    """What the event loop's timers do at the marks: every waiter's still-waiting callback runs, in turn."""
    for waiter in list(groups._ACTIVE.get(GROUP, ())):
        waiter._say()


async def test_a_queue_of_300_waiters_is_one_info_line_per_interval(clock, caplog):
    release, held = asyncio.Event(), asyncio.Event()
    holder = asyncio.create_task(_holder(release, held))
    await held.wait()
    waiters = [asyncio.create_task(_waiter(i)) for i in range(300)]
    await _spin()
    clock[0] += groups.STILL_FIRST
    _timers_fire()
    lines = said(caplog, "lease.waiting")
    assert len(lines) == 1 and lines[0].levelno == logging.INFO and "waiting=300" in lines[0].getMessage()
    clock[0] += groups.STILL_EVERY
    _timers_fire()
    lines = said(caplog, "lease.waiting")
    assert len(lines) == 2 and lines[0].levelno == logging.INFO  # the second: its oldest wait is past 15 minutes
    release.set()
    await asyncio.gather(holder, *waiters)


async def test_the_counted_line_is_a_warning_when_the_holder_has_held_too_long(clock, caplog):
    release, held = asyncio.Event(), asyncio.Event()
    holder = asyncio.create_task(_holder(release, held))
    await held.wait()
    waiter = asyncio.create_task(_waiter(1))
    await _spin()
    clock[0] += groups.LEASE_HELD_SAY + 1
    _timers_fire()
    [line] = said(caplog, "lease.waiting")
    assert line.levelno == logging.WARNING
    release.set()
    await asyncio.gather(holder, waiter)


async def test_300_timeouts_at_one_instant_are_one_summary_line_and_no_per_waiter_line(
        clock, caplog, monkeypatch):
    # The turn's wait is a real asyncio timer of deadline minus the replaced clock (100 s). Here it fires when the
    # test says so, after the replaced clock has moved on, so the logged waits are those of a day that ended.
    real_wait_for, ends = asyncio.wait_for, asyncio.Event()

    async def wait_until_the_day_ends(aw, timeout):
        await ends.wait()
        return await real_wait_for(aw, 0)

    monkeypatch.setattr(groups.asyncio, "wait_for", wait_until_the_day_ends)
    release, held = asyncio.Event(), asyncio.Event()
    holder = asyncio.create_task(_holder(release, held))
    await held.wait()
    waiters = [asyncio.create_task(_waiter(i, deadline=clock[0] + 100)) for i in range(300)]
    await _spin()
    clock[0] += 200  # the day ends: every turn's time is up at once
    ends.set()
    await _spin()
    await asyncio.gather(*waiters)
    [summary] = said(caplog, "lease.wait.timeouts")
    assert "count=300" in summary.getMessage() and "longest=200" in summary.getMessage()
    assert [r for r in said(caplog, "lease.wait") if "lease.wait.timeouts" not in r.getMessage()] == []
    release.set()
    await holder
