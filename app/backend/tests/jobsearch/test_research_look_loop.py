"""The careers-page look is a continuous loop in the Research employers hours whenever employers wait for one, with no
tracker import open (2.56.0, docs/PRD.md 25.14; the owner, 2026-12-06: "go, yes to A B C"). Fakes only: no page, no
network."""

import asyncio

import pytest

from app.jobsearch.employers import resolve
from app.jobsearch.missions import catch_up
from app.jobsearch.work import day_tally, schedule_gate
from tests.jobsearch.example_world import example_world  # noqa: F401
from tests.support import OWNER

pytestmark = pytest.mark.usefixtures("example_world")


@pytest.fixture(autouse=True)
async def _clean(js):
    day_tally.reset()
    yield
    await catch_up.stop_looking()
    day_tally.reset()


def _waiting(monkeypatch, left: list[int], chunk=None):
    """`left` employers want a look; each round looks at up to a chunk of them."""
    asked: list[int | None] = []

    async def count(session, owner):
        return left[0]

    async def look(session, owner, limit=None, only=None, go_on=None):
        asked.append(limit)
        took = min(left[0], limit or left[0], 2)
        left[0] -= took
        return {"looked": took}

    monkeypatch.setattr(resolve, "count_wanting_look", count)
    monkeypatch.setattr(resolve, "look", look)
    return asked


async def _end():
    await asyncio.gather(*list(catch_up._looping.values()), return_exceptions=True)


async def test_with_no_catch_up_open_the_loop_looks_at_every_waiting_employer_round_after_round(monkeypatch):
    async def open_hour(session, owner, settings, mission, now=None):
        return True

    monkeypatch.setattr(schedule_gate, "running", open_hour)
    left = [5]
    asked = _waiting(monkeypatch, left)
    assert catch_up.start_looking(OWNER)
    await _end()
    assert left[0] == 0 and len(asked) == 3, "two a round, rounds until none waits"
    assert not catch_up.looping(OWNER)
    cells = day_tally._sets[next(iter(day_tally._sets))]["ran:research_employers"]
    assert cells, "the hour is marked as Research employers' work"


async def test_outside_the_ticked_hours_the_loop_looks_at_nothing(monkeypatch):
    async def shut(session, owner, settings, mission, now=None):
        return False

    monkeypatch.setattr(schedule_gate, "running", shut)
    left = [5]
    asked = _waiting(monkeypatch, left)
    assert catch_up.start_looking(OWNER)
    await _end()
    assert asked == [] and left[0] == 5


async def test_the_hour_ending_between_rounds_stops_the_loop_after_the_round_in_flight(monkeypatch):
    hour = {"on": True}

    async def running(session, owner, settings, mission, now=None):
        return hour["on"]

    monkeypatch.setattr(schedule_gate, "running", running)
    left = [9]
    asked = _waiting(monkeypatch, left)
    real = resolve.look

    async def ending(session, owner, limit=None, only=None, go_on=None):
        hour["on"] = False  # the hour ends while the first round is read
        return await real(session, owner, limit=limit, only=only)

    monkeypatch.setattr(resolve, "look", ending)
    assert catch_up.start_looking(OWNER)
    await _end()
    assert len(asked) == 1 and left[0] == 7


async def test_a_round_that_looked_at_nobody_or_ended_early_ends_the_loop(monkeypatch):
    async def open_hour(session, owner, settings, mission, now=None):
        return True

    async def count(session, owner):
        return 4

    rounds: list[int] = []

    async def look(session, owner, limit=None, only=None, go_on=None):
        rounds.append(1)
        return {"looked": 1, "ended": "line_down"}

    monkeypatch.setattr(schedule_gate, "running", open_hour)
    monkeypatch.setattr(resolve, "count_wanting_look", count)
    monkeypatch.setattr(resolve, "look", look)
    assert catch_up.start_looking(OWNER)
    await _end()
    assert rounds == [1] and not catch_up.looping(OWNER)


async def test_the_schedule_pass_starts_the_loop_when_employers_wait_and_no_catch_up_is_open(monkeypatch):
    from app import db
    from app.jobsearch.missions import core as missions

    async def open_hour(session, owner, settings, mission, now=None):
        return True

    async def count(session, owner):
        return 3

    started: list[str] = []
    monkeypatch.setattr(schedule_gate, "running", open_hour)
    monkeypatch.setattr(resolve, "count_wanting_look", count)
    monkeypatch.setattr(catch_up, "start_looking", lambda owner: started.append(owner) or True)
    async with db.session_factory()() as session:
        await missions.schedule_pass(session, OWNER)
        await session.commit()
    assert started == [OWNER]
