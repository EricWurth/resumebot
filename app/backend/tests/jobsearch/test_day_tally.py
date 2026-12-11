"""The day's tally (`work/day_tally.py`): running numbers added in memory, merged into one engine fact a day, kept
across a restart. Fakes only: the test database, no network, no clock but the days named here."""

import json
from datetime import date

import pytest

from app import db
from app.jobsearch import facts
from app.jobsearch.work import day_tally
from tests.support import OWNER

TODAY = date(2026, 12, 2)
YESTERDAY = date(2026, 12, 1)


@pytest.fixture(autouse=True)
def _fresh(js):
    day_tally.reset()
    yield
    day_tally.reset()


async def _stored(day=TODAY) -> dict | None:
    async with db.session_factory()() as session:
        text = await facts.get(session, OWNER, day_tally.key_of(day))
    return json.loads(text) if text else None


async def _read(day=TODAY) -> dict:
    async with db.session_factory()() as session:
        return await day_tally.read(session, OWNER, day)


def test_the_key_names_the_day():
    assert day_tally.key_of(TODAY) == "tally:2026-12-02"


async def test_numbers_survive_a_restart():
    day_tally.add(TODAY, "looks", 3)
    day_tally.top(TODAY, "seconds", 40)
    day_tally.member(TODAY, "hosts", "a.example")
    await day_tally.flush(OWNER)
    day_tally.reset()  # the engine restarts: memory is empty
    got = await _read()
    assert got["sums"] == {"looks": 3} and got["maxes"] == {"seconds": 40} and got["sets"] == {"hosts": ["a.example"]}


async def test_two_flushes_add_and_do_not_replace():
    day_tally.add(TODAY, "looks", 2)
    await day_tally.flush(OWNER)
    day_tally.add(TODAY, "looks", 5)
    await day_tally.flush(OWNER)
    assert (await _stored())["sums"] == {"looks": 7}


async def test_a_max_keeps_the_larger_across_flushes():
    day_tally.top(TODAY, "busy", 90)
    await day_tally.flush(OWNER)
    day_tally.top(TODAY, "busy", 30)
    await day_tally.flush(OWNER)
    assert (await _stored())["maxes"] == {"busy": 90}
    day_tally.top(TODAY, "busy", 120)
    await day_tally.flush(OWNER)
    assert (await _stored())["maxes"] == {"busy": 120}


async def test_sets_union_and_are_capped():
    day_tally.member(TODAY, "hosts", "a")
    await day_tally.flush(OWNER)
    day_tally.member(TODAY, "hosts", "b")
    day_tally.member(TODAY, "hosts", "a")
    await day_tally.flush(OWNER)
    assert (await _stored())["sets"]["hosts"] == ["a", "b"]
    for n in range(day_tally.SET_LIMIT + 50):
        day_tally.member(TODAY, "many", f"item-{n}")
    await day_tally.flush(OWNER)
    assert len((await _stored())["sets"]["many"]) == day_tally.SET_LIMIT


async def test_a_flush_that_raises_loses_nothing(monkeypatch):
    day_tally.add(TODAY, "looks", 4)
    day_tally.member(TODAY, "hosts", "a")
    real = facts.put

    async def broken(*args, **kwargs):
        raise RuntimeError("database busy")

    monkeypatch.setattr(facts, "put", broken)
    with pytest.raises(RuntimeError):
        await day_tally.flush(OWNER)
    assert await _stored() is None
    day_tally.add(TODAY, "looks", 1)  # added while the flush was failing
    monkeypatch.setattr(facts, "put", real)
    await day_tally.flush(OWNER)
    stored = await _stored()
    assert stored["sums"] == {"looks": 5} and stored["sets"] == {"hosts": ["a"]}


async def test_yesterday_and_today_land_in_two_facts():
    day_tally.add(YESTERDAY, "looks", 1)
    day_tally.add(TODAY, "looks", 2)
    await day_tally.flush(OWNER)
    assert (await _stored(YESTERDAY))["sums"] == {"looks": 1}
    assert (await _stored(TODAY))["sums"] == {"looks": 2}


async def test_read_before_any_flush_returns_the_pending_part():
    day_tally.add(TODAY, "looks", 2)
    got = await _read()
    assert got["sums"] == {"looks": 2} and await _stored() is None
    await day_tally.flush(OWNER)
    day_tally.add(TODAY, "looks", 1)
    assert (await _read())["sums"] == {"looks": 3}  # stored plus pending, nothing counted twice


async def test_a_flush_with_nothing_pending_takes_no_write_turn():
    turns: list = []
    def watch(waited: float) -> None:
        turns.append(waited)

    db.turn_watchers.append(watch)
    try:
        await day_tally.flush(OWNER)
    finally:
        db.turn_watchers.remove(watch)
    assert turns == [] and await _stored() is None


async def test_the_tally_is_not_forgotten_with_the_asks():
    day_tally.add(YESTERDAY, "looks", 1)
    await day_tally.flush(OWNER)
    async with db.session_factory()() as session:
        from datetime import UTC, datetime, timedelta

        await facts.age_out(session, OWNER, datetime.now(UTC) + timedelta(days=3))
        await session.commit()
    assert (await _stored(YESTERDAY))["sums"] == {"looks": 1}
