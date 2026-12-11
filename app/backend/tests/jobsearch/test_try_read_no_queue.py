"""An owner's one-off try never queues behind a night's read of the same job system, and an owner job has a time limit
(docs/PRD.md path 50.5). Found when a live try waited behind every board of the night for 16 minutes with no word.
Made-up sites; no network, no sleeping (the night's offset is marked passed, the limit is a few milliseconds)."""

import asyncio

import pytest

from app import db
from app import settings as app_settings
from app.jobsearch.fetch import groups, polite
from app.jobsearch.owner_actions import runner
from app.jobsearch.owner_actions.registry import REGISTRY, Action, Args, Ctx, Outcome
from tests.support import EXAMPLE_SYSTEM, OWNER

from .test_owner_site_try import _employer, _site

GROUP = groups.SYSTEM_PREFIX + EXAMPLE_SYSTEM


@pytest.fixture(autouse=True)
def acts_for_the_tester(monkeypatch):
    monkeypatch.setattr(app_settings.settings, "owner", OWNER)


def _night() -> groups.Night:
    night = groups.Night("2026-11-20")
    night.started.add(GROUP)  # its start offset has passed: no sleeping
    return night


async def test_a_try_on_a_group_the_night_holds_answers_not_read_at_once_with_the_reason(js, monkeypatch):
    employer = await _employer("Acme")
    await _site("acme.example.test", kind="none", employer=employer)

    class Quiet:
        deadline = None
        requests = 0

        async def close(self):
            pass

    monkeypatch.setattr(polite, "make", Quiet)
    holding, release = asyncio.Event(), asyncio.Event()

    async def the_night():
        async with _night().turn(GROUP):
            holding.set()
            await release.wait()

    reading = asyncio.create_task(the_night())
    await holding.wait()
    try:
        got = await asyncio.wait_for(runner.do(OWNER, "sites.try_read", {"site": "acme.example.test"}), 5)
    finally:
        release.set()
        await reading
    result = got["result"]
    assert result["status"] == "not_read" and result["seen"] == 0
    assert "the night is reading this job system now; try again after it" in result["fault"]


async def test_a_try_on_a_group_nobody_reads_takes_its_turn():
    alone = groups.Night("one-off")
    alone.spread = False
    async with alone.turn(GROUP):
        pass


async def test_a_night_with_boards_waiting_turns_a_try_away_between_two_boards():
    night = _night()
    first, second = asyncio.Event(), asyncio.Event()
    order: list[str] = []

    async def board(name: str, begun: asyncio.Event):
        async with night.turn(GROUP):
            order.append(name)
            begun.set()
            await asyncio.sleep(0)

    one = asyncio.create_task(board("one", first))
    two = asyncio.create_task(board("two", second))  # queued behind the first, as the night queues every board
    await first.wait()
    alone = groups.Night("one-off")
    alone.spread = False
    with pytest.raises(groups.NightBusy):
        async with alone.turn(GROUP):
            raise AssertionError("a try may not interleave with the night")
    await asyncio.gather(one, two)
    assert order == ["one", "two"]
    async with alone.turn(GROUP):  # the night is over: the group is free
        pass


async def test_a_nights_boards_still_go_one_at_a_time():
    night = _night()
    inside = 0
    most = 0

    async def board():
        nonlocal inside, most
        async with night.turn(GROUP):
            inside += 1
            most = max(most, inside)
            await asyncio.sleep(0)
            inside -= 1

    await asyncio.gather(*(board() for _ in range(4)))
    assert most == 1


class _NoArgs(Args):
    pass


async def test_an_owner_job_past_its_limit_ends_failed_with_words_and_frees_one_at_a_time(js, monkeypatch):
    async def run(ctx: Ctx, args: _NoArgs) -> Outcome:
        await asyncio.Event().wait()
        return Outcome({})

    monkeypatch.setitem(REGISTRY, "test.stuck", Action("test.stuck", "stuck", _NoArgs, run, writes=True, long=True,
                                                       one_at_a_time=True, limit=0.01))
    monkeypatch.setattr(runner, "WAIT_SECONDS", 0.0)
    got = await runner.do(OWNER, "test.stuck", {})
    await runner.settle()
    async with db.session_factory()() as session:
        shown = await runner.job(session, OWNER, got["job"])
    assert shown["state"] == "failed"
    assert "took longer than" in shown["reason"] and "was stopped; nothing more was read" in shown["reason"]
    again = await runner.do(OWNER, "test.stuck", {})  # not refused: the first no longer holds one_at_a_time
    assert again["job"] != got["job"]
    await runner.settle()


async def test_try_read_says_how_it_is_reading_before_it_reads(js, monkeypatch):
    from app.jobsearch.postings import site_reads

    await _site("req.example.test")
    said: list[str] = []

    async def say(self, line):
        said.append(line)

    class Quiet:
        deadline = None
        requests = 0

        async def close(self):
            pass

    async def by_skill(session, owner, fetch, reads, now=None):
        assert said, "the line is said before the read"
        return {"seen": 0, "new": 0, "failed": 0, "unread": 0, "faults": []}

    monkeypatch.setattr(Ctx, "say", say)
    monkeypatch.setattr(polite, "make", Quiet)
    monkeypatch.setattr(site_reads, "refresh", by_skill)
    await runner.do(OWNER, "sites.try_read", {"site": "req.example.test"})
    assert said and "reading" in said[0] and "req.example.test" in said[0] and "request" in said[0]
    assert REGISTRY["sites.try_read"].limit == 300


async def test_a_cancelled_waiting_turn_and_a_turn_that_raises_leave_no_count_behind():
    night = _night()
    held, release = asyncio.Event(), asyncio.Event()

    async def holder():
        async with night.turn(GROUP):
            held.set()
            await release.wait()

    first = asyncio.create_task(holder())
    await held.wait()
    waiting = asyncio.create_task(night.turn(GROUP).__aenter__())
    await asyncio.sleep(0)
    waiting.cancel()
    release.set()
    await first
    with pytest.raises(RuntimeError):
        async with night.turn(GROUP):
            raise RuntimeError("a read blew up")
    alone = groups.Night("one-off")
    alone.spread = False
    async with alone.turn(GROUP):  # nothing counts: the try goes through
        pass


async def test_a_counted_turn_whose_task_is_done_does_not_count():
    """Found live: a try was turned away at 05:04 (the night's read closed, no board read all night). Old: the count
    of the night's turns, kept apart from the tasks it counted, could stay above zero for good. New: a waiter counts
    only while its task is going."""

    gone = asyncio.get_running_loop().create_future()
    gone.cancel()
    lease = groups._lease(GROUP)
    lease.queue.append(("a site", groups.TURN, gone))  # a turn whose task ended without leaving
    try:
        alone = groups.Night("one-off")
        alone.spread = False
        async with alone.turn(GROUP):
            pass
    finally:
        lease.queue.clear()


async def test_a_task_cancelled_while_it_waits_for_the_turn_is_no_waiter_and_leaves_the_lock_free():
    night = _night()
    held, release = asyncio.Event(), asyncio.Event()

    async def holder():
        async with night.turn(GROUP):
            held.set()
            await release.wait()

    async def waiter():
        async with night.turn(GROUP):
            pass

    first = asyncio.create_task(holder())
    await held.wait()
    second = asyncio.create_task(waiter())
    await asyncio.sleep(0)
    assert groups.night_wants(GROUP)
    second.cancel()
    release.set()
    await first
    await asyncio.gather(second, return_exceptions=True)
    assert not groups.night_wants(GROUP) and not groups._lease(GROUP).queue


async def test_the_night_is_busy_while_it_holds_the_turn_and_not_after():
    night = _night()
    async with night.turn(GROUP):
        assert groups.night_wants(GROUP)
    assert not groups.night_wants(GROUP)
