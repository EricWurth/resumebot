"""The schedule pass and a busy database (found in a week of nights, diagnosis F6 and F8): a mission whose turn finds
the database busy before any start was tried is not a failed start, and one mission's rollback never stops the next
mission's turn. Fakes only."""

import pytest
from sqlalchemy import func, select

from app import db
from app.errors import Busy
from app.jobsearch.missions import core as missions
from app.jobsearch.models import Mission, MissionRun
from tests.support import OWNER, load_profile


async def _missions(session) -> list[Mission]:
    await load_profile(session, OWNER)
    await missions.ensure(session, OWNER)
    await session.commit()
    return list((await session.scalars(select(Mission).where(Mission.owner == OWNER))).all())


async def _runs(session) -> int:
    return await session.scalar(select(func.count()).select_from(MissionRun)) or 0


async def test_a_busy_database_at_a_tick_that_started_nothing_writes_no_failed_run_and_keeps_the_clock(js, monkeypatch):
    async with db.session_factory()() as session:
        rows = await _missions(session)
        before = {m.key: m.checked_at for m in rows}

        async def busy(session, owner, mission, peak, now):
            raise Busy()

        monkeypatch.setattr(missions, "_tick", busy)
        await missions.schedule_pass(session, OWNER)
        await session.commit()
        assert await _runs(session) == 0, "no 'couldn't start' run: nothing was due and nothing was tried"
        after = {m.key: m.checked_at for m in (await session.scalars(
            select(Mission).where(Mission.owner == OWNER).execution_options(populate_existing=True))).all()}
    assert after == before, "checked_at did not move: the next pass looks again"


async def test_a_busy_database_in_a_start_that_was_tried_is_still_a_failed_start(js, monkeypatch):
    async with db.session_factory()() as session:
        await _missions(session)

        async def busy_in_start(session, owner, mission, peak, now):
            session.info[missions.STARTING] = True
            raise Busy()

        monkeypatch.setattr(missions, "_tick", busy_in_start)
        await missions.schedule_pass(session, OWNER)
        await session.commit()
        runs = (await session.scalars(select(MissionRun))).all()
    assert runs and all(r.outcome == "failed" and "couldn't start" in r.summary for r in runs)


@pytest.mark.parametrize("raising", [RuntimeError("a bug in the first mission"), Busy()])
async def test_a_mission_whose_turn_rolls_back_leaves_the_next_mission_ticking(js, monkeypatch, raising):
    async with db.session_factory()() as session:
        rows = await _missions(session)
        order = [m.key for m in sorted(rows, key=lambda m: not missions._early(m.key))]  # the sweep first
        ticked: list[str] = []

        async def tick(session, owner, mission, peak, now):
            ticked.append(mission.key)  # an expired row would raise here instead of answering
            if len(ticked) == 1:
                mission.checked_at = now  # a change the savepoint rolls back, and the rollback expires the rows
                await session.flush()
                raise raising
            return []

        monkeypatch.setattr(missions, "_tick", tick)
        await missions.schedule_pass(session, OWNER)
        await session.commit()
    assert len(ticked) == len(order) > 1 and sorted(ticked) == sorted(order), "every mission had its turn"
    assert ticked[0] == order[0], "the sweep goes first"
