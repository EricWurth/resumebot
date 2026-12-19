"""Recording a hand-out holds the writer's turn only to write: the look for the same copy and the choice of the old
rows to drop are made on a reader, and the turn gets an insert and a delete by id. Everything here is made up."""

from sqlalchemy import func, select

from app import db
from app.jobsearch import process
from app.jobsearch.missions import search_run as run
from app.models.handout import TaskHandout
from app.planengine import handouts
from tests.support import load_profile

OWNER = "owner"


class Spy:
    """A writer's session that notes every statement it is asked to run."""

    def __init__(self, session):
        self._s = session
        self.statements: list[str] = []

    def __getattr__(self, name):
        return getattr(self._s, name)

    def _note(self, stmt):
        self.statements.append(str(stmt.compile(compile_kwargs={"literal_binds": True})))

    async def scalar(self, stmt, *a, **k):
        self._note(stmt)
        return await self._s.scalar(stmt, *a, **k)

    async def scalars(self, stmt, *a, **k):
        self._note(stmt)
        return await self._s.scalars(stmt, *a, **k)

    async def execute(self, stmt, *a, **k):
        self._note(stmt)
        return await self._s.execute(stmt, *a, **k)


async def _a_run():
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        started = await run.start_round(session, OWNER, focus="banks")
        await session.commit()
        return started.id if hasattr(started, "id") else started


async def _record(spy, run_id, n):
    return await handouts.record(
        spy, OWNER, run_id, {"n": n}, title="t", process=process.ROUND, step=process.SCOUT_STEP)


async def test_the_look_for_a_copy_and_the_prune_are_not_run_in_the_writers_turn(js, monkeypatch):
    run_id = await _a_run()
    monkeypatch.setattr(handouts, "KEEP_PER_OWNER", 2)
    monkeypatch.setattr(handouts, "KEEP_PER_STEP", 2)
    async with db.session_factory()() as session:
        for n in range(3):
            await _record(session, run_id, n)
            await session.commit()
    async with db.session_factory()() as session:
        spy = Spy(session)
        await _record(spy, run_id, 99)
        await session.commit()
    looks = [s for s in spy.statements if s.lstrip().upper().startswith("SELECT") and "task_handouts" in s]
    assert looks == [], f"the look for the copy ran in the writer's session: {looks}"
    assert not any("OFFSET" in s for s in spy.statements), spy.statements
    async with db.read_session_factory()() as session:
        assert await session.scalar(select(func.count()).select_from(TaskHandout)) == 2


async def test_the_same_payload_again_only_moves_the_time(js):
    run_id = await _a_run()
    async with db.session_factory()() as session:
        first = await _record(session, run_id, 1)
        await session.commit()
        first_id = first.id
    async with db.session_factory()() as session:
        again = await _record(session, run_id, 1)
        await session.commit()
    assert again.id == first_id
    async with db.read_session_factory()() as session:
        assert await session.scalar(select(func.count()).select_from(TaskHandout)) == 1
