"""The read skips a rested or stopped board at once and returns by the night's end (found live, 2026-11-29: the
built-in part was still in its step half an hour after the night's end, 722 of 1,056 boards read, the 365 boards of a
rested job system unread). Fakes only; no network, no sleeps past a few hundredths of a second."""

import asyncio
import time
from datetime import UTC, datetime

import httpx
import pytest

from app import db
from app.jobsearch import actions, adapters
from app.jobsearch.employers import core as employers
from app.jobsearch.fetch import groups, host_stops
from app.jobsearch.fetch.polite import Fetcher
from app.jobsearch.postings import index as postings
from tests.support import EXAMPLE_SYSTEM, OWNER

NIGHT = datetime(2026, 10, 8, 5, 0, tzinfo=UTC)
REST = "the job system rests until the owner's next off hours start"


class Asked:
    def __init__(self):
        self.boards = []

    async def read(self, fetch, board):
        self.boards.append(board)
        raise AssertionError("a rested board is never asked")


def _fetch():
    return Fetcher(httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(404))), per_host_seconds=0)


async def _boards(session, count):
    made = []
    for n in range(count):
        e = await employers.find_or_make(session, OWNER, f"Board {n}")
        e.ats, e.board = EXAMPLE_SYSTEM, {"slug": f"b{n}"}
        made.append(e)
    await session.flush()
    return made


@pytest.mark.parametrize("past_the_end", [False, True])
async def test_boards_of_a_rested_system_are_skipped_at_once_and_counted_as_rested(js, monkeypatch, past_the_end):
    """Old: each rested board queued for the group's turn and was asked; New: it is left unread at once, counted as
    rested, no turn taken, no try used, whether or not the night's end has come."""
    asked = Asked()
    monkeypatch.setattr(adapters, "ADAPTERS", {EXAMPLE_SYSTEM: asked})
    monkeypatch.setattr(postings.ats, "board_url", lambda system, board: f"https://jobs.example.test/{board['slug']}")
    monkeypatch.setattr(host_stops, "stopped_reason", lambda url, now=None: REST)
    fetch = _fetch()
    if past_the_end:
        fetch.deadline = time.monotonic() - 1
    async with db.session_factory()() as session:
        await _boards(session, 6)
        done = await asyncio.wait_for(postings.refresh(session, OWNER, fetch, now=NIGHT), 3)
        assert (done["employers"], done["unread"], done["failed"], done["seen"]) == (6, 6, 0, 0)
        assert done["rested"] == (0 if past_the_end else 6)
        assert asked.boards == []


async def test_the_turn_of_a_site_gives_up_at_the_deadline_instead_of_queueing_behind_the_holder(js):
    night = groups.Night("n", window_seconds=100)
    held, release = asyncio.Event(), asyncio.Event()

    async def holder():
        async with groups.site_turn("sys:x", "holder", groups.TURN):
            held.set()
            await release.wait()

    task = asyncio.create_task(holder())
    await held.wait()
    try:
        with pytest.raises(groups.TurnTimeUp):
            async with night.turn("sys:x", "waiter", deadline=groups.now() + 0.05):
                pass
    finally:
        release.set()
        await task


async def test_reads_still_going_after_the_end_and_its_grace_are_cut_off_and_handed_over_as_not_begun(js, monkeypatch):
    monkeypatch.setattr(postings, "CUT_GRACE_SECONDS", 0.1)
    cancelled = []

    async def read(n):
        try:
            await asyncio.sleep(0 if n == 0 else 30)
            return f"read {n}"
        except asyncio.CancelledError:
            cancelled.append(n)
            raise

    got = {}
    async with db.session_factory()() as session:
        async def go():
            async for place, result in postings.finished_first(
                    [read(n) for n in range(4)], session, until=time.monotonic(),
                    cut=lambda place: ("cut", place)):
                got[place] = result

        await asyncio.wait_for(go(), 3)
    assert got[0] == "read 0" and [got[n] for n in (1, 2, 3)] == [("cut", 1), ("cut", 2), ("cut", 3)]
    assert sorted(cancelled) == [1, 2, 3]


def _counted(**c):
    return {"employers": 0, "failed": 0, "seen": 0, "new": 0, "closed": 0, "reopened": 0, "unread": 0, "cut": 0,
            "rested": 0, **c}


async def _parts_with(monkeypatch, built_in, skilled):
    async def plan(*_a, **_k):
        return [], []

    async def none(*_a, **_k):
        return []

    monkeypatch.setattr(actions.site_reads, "plan", plan)
    monkeypatch.setattr(actions.read_set, "employers", none)
    monkeypatch.setattr(actions.postings, "refresh", built_in)
    monkeypatch.setattr(actions.site_reads, "refresh", skilled)
    async with db.session_factory()() as session:
        return await actions.read_boards(session, None, {"owner": OWNER})


async def test_a_parts_tail_writes_are_committed_when_it_ends_even_with_no_release_after_them(js, monkeypatch):
    """Old: the part's session was closed with its last flush uncommitted (the night's request counts, saved by
    `Night.save` after the last release). New: each part commits when it ends."""
    async def built_in(session, owner, fetch, only=None, into=None, **_k):
        row = await groups.group_row(session, owner, "sys:tail-built-in")
        row.last_requests = 11
        await session.flush()
        return _counted()

    async def skilled(session, owner, fetch, reads, into=None, **_k):
        row = await groups.group_row(session, owner, "sys:tail-skilled")
        row.last_requests = 7
        await session.flush()
        return _counted()

    await _parts_with(monkeypatch, built_in, skilled)
    async with db.session_factory()() as session:
        assert (await groups.group_row(session, OWNER, "sys:tail-built-in")).last_requests == 11
        assert (await groups.group_row(session, OWNER, "sys:tail-skilled")).last_requests == 7


async def test_the_two_parts_share_one_fetcher_and_one_night_so_one_host_pace(js, monkeypatch):
    seen = {}

    async def built_in(session, owner, fetch, only=None, into=None, **_k):
        seen["built_in"] = (fetch, await groups.begin(session, owner, NIGHT, ["g"]))
        return _counted()

    async def skilled(session, owner, fetch, reads, into=None, **_k):
        seen["skilled"] = (fetch, await groups.begin(session, owner, NIGHT, ["g"]))
        return _counted()

    await _parts_with(monkeypatch, built_in, skilled)
    assert seen["built_in"][0] is seen["skilled"][0], "one fetcher: one pace per host"
    assert seen["built_in"][1] is seen["skilled"][1], "one Night: one pacer per group"
