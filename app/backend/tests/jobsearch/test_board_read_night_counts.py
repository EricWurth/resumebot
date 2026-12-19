"""Three counts of a night's board read (lane L5): the texts' number is reserved before it is read (B9), a recipe
site paused at the gate tells the run when its pause ends (B10), and a second run in the same block replaces the
first one's expectation of a group instead of adding to it (B11). Made-up systems and hosts; no network."""

import asyncio
import uuid
from datetime import timedelta
from types import SimpleNamespace

import pytest

from app import db
from app.jobsearch.fetch import groups, host_stops
from app.jobsearch.postings import read_progress, texts_first
from app.settings import settings
from tests.jobsearch.test_board_reads_record import NIGHT, _fetch, _recipe_sites
from tests.support import OWNER


class _Session:
    """What `_group` asks of its session: nothing is stored."""

    def add_all(self, rows) -> None:
        pass

    async def commit(self) -> None:
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc) -> None:
        return None


async def test_three_groups_read_no_more_than_the_texts_left(monkeypatch):
    """`left` was trimmed to at read time and taken from only after the reads: each worker saw all of it."""
    monkeypatch.setattr(texts_first.db, "session_factory", lambda: (lambda: _Session()))

    async def noted(session, count):
        return None
    monkeypatch.setattr(texts_first.read_progress, "note_details", noted)
    work = texts_first.Worker(OWNER, SimpleNamespace(deadline=None), 5)
    served: set = set()
    read: list[int] = []
    gate = asyncio.Event()

    async def next_slice(system, tried):
        if system in served:
            return [], False
        served.add(system)
        return [SimpleNamespace(id=uuid.uuid4()) for _ in range(20)], True
    work.next_slice = next_slice

    async def read_slice(work_, session, group, system, slice_, save):
        read.append(len(slice_))
        if len(read) == 3:
            gate.set()
        await gate.wait()  # all three workers hold their slice before any is read
        return texts_first.postings.DetailsTold()

    monkeypatch.setattr(texts_first, "_read_slice", read_slice)
    monkeypatch.setattr(texts_first, "LOOK_AGAIN", 0.01)
    tasks = [asyncio.create_task(texts_first._group(work, s)) for s in ("sysa", "sysb", "sysc")]
    await asyncio.sleep(0.2)
    for t in tasks:
        t.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    assert sum(read) <= 5


# --- B10 ----------------------------------------------------------------------------------------------------------

async def test_a_recipe_site_paused_at_the_gate_tells_the_run_when_its_pause_ends(js, monkeypatch):
    """The built-in read tells the run (`note_pause_end`); the recipe sites' read did not, so the schedule never
    started the read again in the block the pause ends in."""
    from app.jobsearch.postings import site_reads

    end = NIGHT + timedelta(hours=24)
    told: list = []

    async def note(session, at):
        told.append(at)
    monkeypatch.setattr(read_progress, "note_pause_end", note)
    await _recipe_sites(2)
    async with db.session_factory()() as session:
        _built_in, reads = await site_reads.plan(session, OWNER, [])
        # the refusal comes after the plan: the sites are met stopped when each is about to be read
        monkeypatch.setattr(host_stops, "stopped_reason", lambda url, now=None: "a first refusal")
        monkeypatch.setattr(host_stops, "stop_ends", lambda url, now=None: end)
        await site_reads.refresh(session, OWNER, _fetch(), reads, NIGHT)
        await session.commit()
    assert told == [end]


# --- B11 ----------------------------------------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    monkeypatch.setattr(settings, "timezone", "UTC")
    groups._NIGHTS.clear()
    yield
    groups._NIGHTS.clear()


GROUP = "plain.test"


async def _begin(run, boards: int):
    token = read_progress.READ_RUN.set(run)
    try:
        async with db.session_factory()() as session:
            return await groups.begin(session, OWNER, NIGHT, [GROUP] * boards)
    finally:
        read_progress.READ_RUN.reset(token)


async def test_a_second_run_in_the_block_owes_its_own_boards_not_the_sum(js):
    first = await _begin(uuid.uuid4(), 10)
    left_once = first.pacer(GROUP).left
    night = await _begin(uuid.uuid4(), 10)
    assert night.owed[GROUP] == 10
    assert night.pacer(GROUP).left == left_once
    for _ in range(10):
        night.boards_done[GROUP] += 1
    assert night.finished(GROUP)


async def test_two_parts_of_one_run_still_sum(js):
    run = uuid.uuid4()
    await _begin(run, 10)
    night = await _begin(run, 5)
    assert night.owed[GROUP] == 15
