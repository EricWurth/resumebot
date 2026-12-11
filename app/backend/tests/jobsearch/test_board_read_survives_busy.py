"""A busy database does not wipe the board read's counts or make it report no sites (docs/PRD.md 28.17, 39): a progress
note that meets `Busy` is retried, a part that fails keeps what it had counted, a read taken up again tells the whole
night, and "no switched-on site" is said only when there is none. Fakes only; the busy wait is an injected sleep."""

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app import db
from app.errors import Busy
from app.jobsearch import actions
from app.jobsearch.missions import boards_night, busy
from app.jobsearch.missions import core as missions
from app.jobsearch.models import Mission, MissionRun
from app.jobsearch.postings import read_progress
from tests.jobsearch.test_boards_night import _commits_busy, _running_read, _setup, board  # noqa: F401  (board is a fixture)
from tests.night._clock import virtual
from tests.support import OWNER


async def _a_running_read(started: dict | None = None):
    async with db.session_factory()() as session:
        await missions.ensure(session, OWNER)
        read = await session.scalar(select(Mission).where(Mission.owner == OWNER, Mission.key == missions.READ))
        entry = MissionRun(owner=OWNER, mission_id=read.id, started_by="schedule", outcome="running",
                           started_at=datetime(2026, 11, 24, 1, 0, tzinfo=UTC), summary="Reading.",
                           started=started or {"reading": True})
        session.add(entry)
        await session.commit()
        return entry.id


async def _started(run_id) -> dict:
    async with db.session_factory()() as session:
        return dict((await session.get(MissionRun, run_id)).started)


@pytest.fixture
def waits(monkeypatch):
    seen: list[float] = []

    async def pause(seconds):
        seen.append(seconds)
    monkeypatch.setattr(busy, "sleep", pause)
    return seen


async def test_a_busy_progress_note_is_tried_again_and_the_site_is_noted(js, monkeypatch, waits):
    run_id = await _a_running_read()
    read_progress.READ_RUN.set(run_id)
    site = uuid.uuid4()
    ids = [site]
    with monkeypatch.context() as patched:
        tried = _commits_busy(patched, 2)
        async with db.session_factory()() as step:
            await read_progress.note_sites(step, ids)
    assert len(tried) == 3 and waits == [30, 60], "it waited with the app's busy backoff, twice"
    assert (await _started(run_id))["sites_done"] == [str(site)] and ids == [], "noted, and let go of"


async def test_a_note_that_stays_busy_fails_nothing_and_keeps_the_ids_for_the_next_note(js, monkeypatch, waits):
    run_id = await _a_running_read()
    read_progress.READ_RUN.set(run_id)
    ids = [uuid.uuid4()]
    with monkeypatch.context() as patched:
        _commits_busy(patched, 99)
        async with db.session_factory()() as step:
            await read_progress.note_sites(step, ids)  # raises nothing
    assert len(ids) == 1 and "sites_done" not in await _started(run_id)
    async with db.session_factory()() as step:
        await read_progress.note_sites(step, ids)
    assert (await _started(run_id))["sites_done"] and ids == [], "the next note carries it"


async def test_a_batch_that_stays_busy_is_not_counted_done_in_the_day_tally_until_it_is_noted(js, monkeypatch, waits):
    from app.jobsearch.work import day_tally, hours

    day_tally.reset()
    read_progress.READ_RUN.set(await _a_running_read())
    ids = [uuid.uuid4(), uuid.uuid4()]
    with monkeypatch.context() as patched:
        _commits_busy(patched, 99)
        async with db.session_factory()() as step:
            await read_progress.note_sites(step, ids)
    assert day_tally._sums.get(hours.day_of(), {}).get("done:boards") is None
    async with db.session_factory()() as step:
        await read_progress.note_sites(step, ids)
    assert day_tally._sums[hours.day_of()]["done:boards"] == 2
    day_tally.reset()


async def test_texts_owed_and_filled_are_put_in_the_day_tally(js):
    from app.jobsearch.work import day_tally, hours

    day_tally.reset()
    read_progress.READ_RUN.set(await _a_running_read())
    async with db.session_factory()() as step:
        await read_progress.set_details_total(step, 300)
        await read_progress.note_details(step, 25)
    today = hours.day_of()
    assert day_tally._maxes[today]["owed:texts"] == 300 and day_tally._sums[today]["done:texts"] == 25
    day_tally.reset()


async def test_a_part_that_fails_keeps_the_counts_and_faults_it_had(js):
    async with db.session_factory()() as session:
        async def reads_then_breaks(into):
            counts = {"employers": 349, "failed": 2, "seen": 5000, "new": 4247, "closed": 0, "reopened": 0,
                      "unread": 0, "cut": 0, "rested": 0}
            into.update(counts=counts, faults=[(0, {"employer": "Fabrikam", "why": "gone", "kind": "failed"})],
                        rests={"asked to slow down": None})
            raise RuntimeError("a bug after 349 sites")

        got = await actions._part(session, "the sites' skills", reads_then_breaks)
    assert (got["employers"], got["seen"], got["new"]) == (349, 5000, 4247), "what it read stays counted"
    assert got["failed"] == 3 and [f["employer"] for f in got["faults"]] == ["Fabrikam", "the sites' skills"]
    assert got["rests"] == ["asked to slow down"]


async def test_a_part_that_fails_before_it_counts_anything_is_one_failure(js):
    async with db.session_factory()() as session:
        async def breaks(into):
            raise RuntimeError("no counts yet")
        got = await actions._part(session, "the employers' boards", breaks)
    assert (got["employers"], got["failed"], len(got["faults"])) == (0, 1, 1)


async def test_the_runs_counts_add_up_across_parts_and_stretches_and_a_fresh_read_clears_them(js):
    run_id = await _a_running_read()
    read_progress.READ_RUN.set(run_id)
    first = {"employers": 349, "seen": 10, "new": 4, "faults": [{"why": "a"}], "rests": ["r"]}
    async with db.session_factory()() as step:
        await read_progress.note_counts(step, first)
        await read_progress.note_counts(step, {"employers": 349, "seen": 5, "new": 1, "rests": ["r"]})
    noted = await read_progress.counts_noted()
    assert (noted["employers"], noted["seen"], noted["new"]) == (349, 15, 5), "sites are not counted twice"
    assert noted["rests"] == ["r"] and noted["faults"] == [{"why": "a"}]
    async with db.session_factory()() as step:
        await read_progress.reset(step)
    assert await read_progress.counts_noted() is None


@pytest.mark.usefixtures("board")
async def test_a_read_taken_up_again_tells_the_whole_nights_counts(js, monkeypatch):
    """Old behaviour: the summary came from the last stretch alone, so the stretch that took up the read (every site
    already done) told 0 new postings, or no site at all. New: the run's noted counts are the night's (PRD 28.17)."""
    await _setup()

    async def cut(*_a, **_k):
        raise asyncio.CancelledError  # the restart: after the boards were read and noted, before the step ended

    with monkeypatch.context() as patched:
        patched.setattr(actions, "_recipes_upkeep", cut)
        async with db.session_factory()() as session:
            entry = await _running_read(session, timedelta(0))
            entry_id = entry.id
            await session.commit()
        read_progress.READ_RUN.set(entry_id)
        with pytest.raises(asyncio.CancelledError):
            await boards_night.read_boards(OWNER, details_per_night=0)
    outcome, summary, counts = await boards_night.read_boards(OWNER, details_per_night=0, resume=True)
    assert outcome == "done" and "No switched-on site" not in summary
    assert summary.startswith("Read 1 employer board: 3 new postings."), "the first stretch's postings are told too"
    assert (counts["employers"], counts["new"]) == (1, 3)


async def test_a_read_that_failed_before_counting_a_site_says_it_failed_not_that_no_site_is_on(js, monkeypatch):
    async def breaks(*_a, **_k):
        raise RuntimeError("the sites could not be planned")
    monkeypatch.setattr(actions.site_reads, "plan", breaks)
    outcome, summary, _counts = await boards_night.read_boards(OWNER, details_per_night=0)
    assert outcome == "failed" and "the sites could not be planned" in summary
    assert "No switched-on site" not in summary


def _counted(seen: int, new: int, employers: int = 40) -> dict:
    return {"employers": employers, "failed": 0, "seen": seen, "new": new, "closed": 0, "reopened": 0, "unread": 0,
            "cut": 0, "rested": 0}


@virtual
async def test_a_part_cancelled_after_two_batches_leaves_its_counts_on_the_run(js):
    """Found in a week of nights (diagnosis F1): the counts were noted once, after both parts, so a read killed at the
    night's end lost every site it had counted. New: each batch of sites and the part's end note them."""
    run_id = await _a_running_read()
    read_progress.READ_RUN.set(run_id)
    never = asyncio.Event()

    async def two_boards_then_waits(into):
        counts = _counted(0, 0)
        into.update(counts=counts, faults=[], rests={})
        async with db.session_factory()() as step:
            counts.update(seen=120, new=7)
            await read_progress.note_sites(step, [uuid.uuid4()])
            counts.update(seen=260, new=19)
            await read_progress.note_sites(step, [uuid.uuid4()])
        await never.wait()  # the night ends here

    async with db.session_factory()() as session:
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(0.3):
                await actions._part(session, "the employers' boards", two_boards_then_waits)
    noted = await read_progress.counts_noted()
    assert (noted["employers"], noted["seen"], noted["new"]) == (40, 260, 19)


async def test_a_part_that_ends_replaces_its_batch_notes_and_never_adds_to_them(js):
    run_id = await _a_running_read()
    read_progress.READ_RUN.set(run_id)

    async def reads(into):
        counts = _counted(100, 5)
        into.update(counts=counts, faults=[], rests={})
        async with db.session_factory()() as step:
            await read_progress.note_sites(step, [uuid.uuid4()])
        counts.update(seen=150, new=9)
        return {**counts, "faults": [], "rests": []}

    async with db.session_factory()() as session:
        await actions._part(session, "the employers' boards", reads)
        await actions._part(session, "the sites' skills", reads)
    noted = await read_progress.counts_noted()
    assert (noted["seen"], noted["new"], noted["employers"]) == (300, 18, 80), "two parts add; a part's own notes don't"


async def test_a_stretch_taken_up_again_adds_to_the_stretch_that_was_killed(js):
    run_id = await _a_running_read()
    read_progress.READ_RUN.set(run_id)

    async def killed(into):
        into.update(counts=_counted(500, 30, employers=349), faults=[], rests={})
        async with db.session_factory()() as step:
            await read_progress.note_sites(step, [uuid.uuid4()])
        raise asyncio.CancelledError

    async with db.session_factory()() as session:
        with pytest.raises(asyncio.CancelledError):
            await actions._part(session, "the employers' boards", killed)
    async def carries_on(into):
        into.update(counts=_counted(40, 3, employers=349), faults=[], rests={})
        return {**_counted(40, 3, employers=349), "faults": [], "rests": []}

    async with db.session_factory()() as session:
        await actions._part(session, "the employers' boards", carries_on)
    noted = await read_progress.counts_noted()
    assert (noted["seen"], noted["new"], noted["employers"]) == (540, 33, 349), "the killed stretch's counts stay"


async def test_a_part_that_finds_the_database_busy_is_tried_once_more_and_a_second_busy_is_its_failure(js):
    tries: list[int] = []

    async def busy_once(into):
        tries.append(1)
        if len(tries) == 1:
            raise Busy()
        return {**_counted(10, 2), "faults": [], "rests": []}

    async with db.session_factory()() as session:
        got = await actions._part(session, "the employers' boards", busy_once)
        assert len(tries) == 2 and got["seen"] == 10 and got["failed"] == 0

        async def always_busy(into):
            tries.append(1)
            raise Busy()

        got = await actions._part(session, "the sites' skills", always_busy)
    assert len(tries) == 4 and got["failed"] == 1 and got["faults"][0]["employer"] == "the sites' skills"


@pytest.mark.parametrize("replies", [2, busy.BUSY_TRIES + 1])
async def test_a_read_whose_closing_write_meets_busy_writes_it_again_and_ends_the_run(js, monkeypatch, waits, replies):
    """Found 2026-12-01 night: the read's last write met `Busy`, the task died and the run stayed running.

    Also (night-read-01): the closing write has more tries than a step's four, so a database busy past a step's
    own tries still leaves the run ended."""
    run_id = await _a_running_read()

    async def read(*args):
        return "done", "Read.", {}

    monkeypatch.setattr(boards_night, "read_boards", read)
    with monkeypatch.context() as patched:
        tried = _commits_busy(patched, replies)
        await boards_night._finish(run_id, OWNER, 10)
    if replies == 2:
        assert len(tried) == 3 and waits == [30, 60]
    else:
        assert len(tried) > busy.BUSY_TRIES
    async with db.session_factory()() as session:
        assert (await session.get(MissionRun, run_id)).outcome == "done"


async def test_the_failure_mark_of_a_step_that_met_busy_is_written_again(js, waits):
    seen = []

    class Engine:
        async def complete(self, session, instance_id, step, **kw):
            seen.append(1)
            if len(seen) < 3:
                raise Busy()

    await boards_night._fail(Engine(), uuid.uuid4(), "Keep_current", RuntimeError("x"))
    assert len(seen) == 3


async def test_the_schedule_pass_drives_a_running_read_that_has_no_task_again(js, monkeypatch):
    """The read's task died (its writes stayed busy) and the run is still running: the pass takes it up as a resume."""
    from app.jobsearch.missions.kinds.read_boards import KIND
    launched: list = []
    monkeypatch.setattr(boards_night, "start_in_background", lambda *a: launched.append(a))
    run_id = await _a_running_read({"reading": True, "details_per_night": 10})
    async with db.session_factory()() as session:
        entry = await session.get(MissionRun, run_id)
        mission = await session.get(Mission, entry.mission_id)
        await KIND.tend(session, OWNER, mission, entry, False, datetime.now(UTC))
        await session.commit()
    assert launched == [(run_id, OWNER, 10, True)]
    # a read whose task is alive is left alone
    launched.clear()
    boards_night._tasks[run_id] = asyncio.get_running_loop().create_future()
    try:
        async with db.session_factory()() as session:
            entry = await session.get(MissionRun, run_id)
            mission = await session.get(Mission, entry.mission_id)
            await KIND.tend(session, OWNER, mission, entry, False, datetime.now(UTC))
            await session.commit()
    finally:
        boards_night._tasks.pop(run_id, None)
    assert launched == []


def _raw_locked() -> Exception:
    """What a statement raises when SQLite itself answers busy: a driver error wrapped by SQLAlchemy."""
    import sqlite3

    from sqlalchemy.exc import OperationalError

    inner = sqlite3.OperationalError("database is locked")
    inner.sqlite_errorcode = 5  # type: ignore[attr-defined]  # SQLITE_BUSY
    return OperationalError("UPDATE x", {}, inner)


def _pool_timeout() -> Exception:
    from sqlalchemy.exc import TimeoutError as PoolTimeout

    return PoolTimeout("QueuePool limit reached")


@pytest.mark.parametrize("make", [_raw_locked, _pool_timeout])
async def test_a_part_that_meets_a_raw_busy_fault_is_tried_once_more(js, make):
    """Found in the nights of 2026-12-04 and 12-10: the retry tested `Busy` alone, so a pool timeout or a raw SQLite
    busy error (which the log shows as 'Busy') abandoned the part with no second try. New: `db.is_busy` decides."""
    tries: list[int] = []

    async def busy_once(into):
        tries.append(1)
        if len(tries) == 1:
            raise make()
        return {**_counted(10, 2), "faults": [], "rests": []}

    async with db.session_factory()() as session:
        got = await actions._part(session, "the employers' boards", busy_once)
    assert len(tries) == 2 and got["seen"] == 10 and got["failed"] == 0


async def test_a_part_that_meets_a_raw_busy_fault_twice_fails_and_another_fault_is_not_retried(js):
    tries: list[int] = []

    async def always_locked(into):
        tries.append(1)
        raise _raw_locked()

    async def broken(into):
        tries.append(1)
        raise RuntimeError("a bug")

    async with db.session_factory()() as session:
        got = await actions._part(session, "the employers' boards", always_locked)
        assert len(tries) == 2 and got["failed"] == 1
        await actions._part(session, "the sites' skills", broken)
    assert len(tries) == 3
