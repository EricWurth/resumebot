"""Figure `owner_waits` (docs/PRD.md path 50.5, G15): how long the owner waits. Door only. Made-up roles, an injected
clock, the test database; no network, no model calls."""

from datetime import UTC, date, datetime, timedelta

import pytest

from app import db
from app.jobsearch import stages
from app.jobsearch.figures import owner_waits
from app.jobsearch.models import CheckJob, Opportunity, ParseJob, StageMove
from app.jobsearch.work import day_tally, engine_asks
from tests.support import OWNER

DAY = date(2026, 12, 2)
START = datetime(2026, 12, 2, 5, tzinfo=UTC)
END = START + timedelta(days=1)
TEN = START + timedelta(hours=5)


@pytest.fixture(autouse=True)
def _fresh(js):
    day_tally.reset()
    yield
    day_tally.reset()


async def _figure():
    async with db.read_session_factory()() as session:
        return await owner_waits.section(session, OWNER, DAY, START, END)


async def test_an_added_job_waits_minutes_for_its_text_and_its_score(js):
    async with db.session_factory()() as session:
        role = Opportunity(owner=OWNER, slug="a", company="Co a", title="Role a", match_key="co a|role a",
                           origin="owner", fit=5, created_at=TEN, description_at=TEN + timedelta(minutes=20))
        session.add(role)
        await session.flush()
        session.add(StageMove(owner=OWNER, role_id=role.id, from_status=stages.CLEANSED_DATA,
                              to_status=stages.FIRST_IMPRESSION, at=TEN + timedelta(minutes=35)))
        await session.commit()
    got = await _figure()
    assert got.door["added_job"] == {"median_minutes_to_text": 20.0, "median_minutes_to_score": 35.0, "n": 1}


async def test_a_scouted_role_is_not_an_added_job(js):
    async with db.session_factory()() as session:
        session.add(Opportunity(owner=OWNER, slug="s", company="Co s", title="Role s", match_key="co s|role s",
                                origin="scout", fit=5, created_at=TEN, description_at=TEN + timedelta(minutes=5)))
        await session.commit()
    assert await _figure() is None


async def test_a_parse_click_and_a_check_click_say_seconds_to_their_result(js):
    async with db.session_factory()() as session:
        for n, secs in enumerate((10, 30)):
            session.add(ParseJob(owner=OWNER, text=f"t{n}", state="done", created_at=TEN,
                                 finished_at=TEN + timedelta(seconds=secs)))
        session.add(CheckJob(owner=OWNER, scope="posting", state="done", created_at=TEN,
                             finished_at=TEN + timedelta(seconds=7)))
        session.add(ParseJob(owner=OWNER, text="x", state="reading", created_at=TEN))  # no result yet: not counted
        await session.commit()
    door = (await _figure()).door
    assert door["parse_click_seconds"] == {"median": 20.0, "max": 30.0, "n": 2}
    assert door["check_click_seconds"] == {"median": 7.0, "max": 7.0, "n": 1}


async def test_the_asks_say_how_many_and_how_long_from_the_days_tally(js):
    day_tally.add(DAY, "ask:site.probe:n", 2)
    day_tally.add(DAY, "ask:site.probe:seconds", 4)
    day_tally.top(DAY, "ask:site.probe:max_s", 3)
    await day_tally.flush(OWNER, DAY)
    got = await _figure()
    assert got.door["asks"] == {"site.probe": {"n": 2, "mean_s": 2.0, "max_s": 3.0}}


async def test_no_owner_activity_returns_none_not_a_zero(js):
    assert await _figure() is None


async def test_an_answered_ask_is_timed_into_the_days_tally(js, monkeypatch):
    ticks = iter([100.0, 102.5])
    monkeypatch.setattr(engine_asks, "_clock", lambda: next(ticks))
    monkeypatch.setattr(engine_asks, "_today", lambda: DAY)

    async def quick(session, owner, args):
        return {"ok": True}

    monkeypatch.setitem(engine_asks._asks, "timed.ask", quick)
    await engine_asks.answer(OWNER, "id1", {"name": "timed.ask", "args": {}})
    got = await _tally()
    assert got["sums"]["ask:timed.ask:n"] == 1 and got["sums"]["ask:timed.ask:seconds"] == 2.5
    assert got["maxes"]["ask:timed.ask:max_s"] == 2.5


async def _tally() -> dict:
    async with db.session_factory()() as session:
        return await day_tally.read(session, OWNER, DAY)


