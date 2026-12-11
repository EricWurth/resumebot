"""Figure `sessions` (docs/PRD.md path 50.5, G7; the owner, 2026-12-03): per kind the day's session minutes (from the
cost row), each lane's busy time (an ended session adds its seconds under `lane:<runner>:busy_s`), the time work waited
with every lane busy, the check-ins that timed out, and the hours the pool was held (usage, peak, budget). Door only.
Fakes only: the test database, an injected clock, made-up names."""

from datetime import UTC, datetime, timedelta

import pytest

from app import db
from app.jobsearch import figures
from app.jobsearch.figures import sessions
from app.jobsearch.models import CostNight
from app.jobsearch.pool import budget, cost_report
from app.jobsearch.work import availability, day_tally, hours, session_lifecycle
from tests.support import OWNER

NOW = datetime(2026, 12, 3, 9, 0, tzinfo=UTC)
DAY = hours.day_of(NOW)


@pytest.fixture(autouse=True)
def _fresh(js):
    day_tally.reset()
    budget.forget_starts()
    sessions.forget()
    yield
    day_tally.reset()
    budget.forget_starts()
    sessions.forget()


async def _figure():
    async with db.session_factory()() as session:
        return await sessions.section(session, OWNER, DAY, hours.day_start(DAY), hours.day_end(DAY))


async def _row(data: dict) -> None:
    async with db.session_factory()() as session:
        session.add(CostNight(owner=OWNER, night=DAY, total_usd=0, sessions=0, data=data))
        await session.commit()


def test_kind_totals_hold_the_seconds_of_each_kind():
    one = {"kind": "analyst", "turns": 1, "tokens": {}, "models": {}, "usd": 1.0, "seconds": 90.0}
    two = {**one, "seconds": 30.0}
    other = {**one, "kind": "writer", "seconds": 600.0}
    totals = cost_report._kind_totals([one, two, other])
    assert totals["analyst"]["seconds"] == 120.0 and totals["writer"]["seconds"] == 600.0


async def test_a_day_with_nothing_recorded_says_nothing():
    assert await _figure() is None


async def test_the_minutes_by_kind_come_from_the_cost_row():
    await _row({"kinds": {"analyst": {"sessions": 2, "usd": 1.5, "seconds": 150.0},
                          "writer": {"sessions": 1, "usd": 2.0, "seconds": 600.0}},
                "total": {"asks_timed_out": 3}})
    door = (await _figure()).door
    assert door["by_kind"] == {"analyst": {"minutes": 2.5, "sessions": 2, "usd": 1.5},
                               "writer": {"minutes": 10.0, "sessions": 1, "usd": 2.0}}
    assert door["checkins_timed_out"] == 3


async def test_ending_two_sessions_adds_their_seconds_to_their_lanes():
    for sid, runner, at, took in (("analyst-a", "session-1", NOW, 120), ("writer-b", "session-1", NOW, 60),
                                  ("analyst-c", "session-2", NOW, 30)):
        budget.note_start(OWNER, sid, at)
        async with db.session_factory()() as session:
            await session_lifecycle.settle(session, OWNER, {"session_id": sid, "state": "ended", "runner": runner},
                                           now=at + timedelta(seconds=took))
            await session.commit()
    assert day_tally._sums[DAY] == {"lane:session-1:busy_s": 180, "lane:session-2:busy_s": 30}
    door = (await _figure()).door
    assert door["lanes"]["busy_minutes"] == 3.5


async def test_an_ended_word_sent_again_counts_the_session_once():
    budget.note_start(OWNER, "analyst-a", NOW)
    word = {"session_id": "analyst-a", "state": "ended", "runner": "session-1"}
    for _ in range(2):
        async with db.session_factory()() as session:
            await session_lifecycle.settle(session, OWNER, word, now=NOW + timedelta(seconds=60))
            await session.commit()
    assert day_tally._sums[DAY] == {"lane:session-1:busy_s": 60}


async def test_a_session_whose_start_was_not_heard_adds_no_busy_time():
    async with db.session_factory()() as session:
        await session_lifecycle.settle(session, OWNER, {"session_id": "analyst-z", "state": "ended",
                                                        "runner": "session-1"}, now=NOW)
        await session.commit()
    assert DAY not in day_tally._sums


def test_the_wait_counts_only_while_work_waits_with_every_lane_busy():
    sessions.note_wait(OWNER, False, NOW)
    sessions.note_wait(OWNER, True, NOW + timedelta(minutes=1))
    sessions.note_wait(OWNER, True, NOW + timedelta(minutes=3))  # still waiting: nothing added yet
    assert DAY not in day_tally._sums
    sessions.note_wait(OWNER, False, NOW + timedelta(minutes=5))  # a lane took it: the span closes
    sessions.note_wait(OWNER, False, NOW + timedelta(minutes=9))
    assert day_tally._sums[DAY] == {"lane:all_busy_wait_s": 240}


async def test_the_wait_and_the_idle_time_are_in_the_door():
    day_tally.add(DAY, "lane:all_busy_wait_s", 300)
    day_tally.add(DAY, "lane:session-1:busy_s", 600)
    door = (await _figure()).door
    assert door["lanes"]["all_busy_wait_minutes"] == 5.0 and door["lanes"]["busy_minutes"] == 10.0
    assert door["lanes"]["idle_minutes"] >= 0


async def test_a_pool_held_by_the_limit_or_the_peak_hours_marks_the_hour():
    sessions.note_hold("usage", NOW)
    sessions.note_hold("usage", NOW + timedelta(minutes=20))  # the same hour
    sessions.note_hold("usage", NOW + timedelta(hours=1))
    sessions.note_hold("peak", NOW)
    sessions.note_hold("budget", NOW)
    sessions.note_hold("paused", NOW)  # not a hold the figure reports
    door = (await _figure()).door
    assert door["holds"] == {"usage": 2, "peak": 1, "budget": 1}


async def test_the_pool_question_marks_its_hold_and_another_question_does_not(monkeypatch):
    async def check(reads, now):
        return availability.Barred(availability.Reason.PEAK, None, "busy hours")

    row = dict(availability._ROWS)
    row[availability.Question.POOL] = (check,)
    row[availability.Question.JOB] = (check,)
    monkeypatch.setattr(availability, "_ROWS", row)
    async with db.session_factory()() as session:
        await availability.barred(session, OWNER, availability.Question.JOB, now=NOW)
        assert DAY not in day_tally._sets
        await availability.barred(session, OWNER, availability.Question.POOL, now=NOW)
    assert day_tally._sets[DAY]["hold:peak"] == {hours.cell_start(NOW).isoformat()}


def test_the_figure_is_in_the_registry_second():
    assert list(figures.SECTIONS)[:2] == ["by_job", "sessions"]


async def test_the_budget_hold_marks_the_hour(monkeypatch):
    async def state(session, owner, now=None):
        return budget.State(budget=10.0, spent=10.0, running=0.0, allowed=10.0, sessions=2)

    monkeypatch.setattr(budget, "state", state)
    async with db.session_factory()() as session:
        assert await budget.hold(session, OWNER, NOW) is not None
    assert day_tally._sets[DAY]["hold:budget"] == {hours.cell_start(NOW).isoformat()}


@pytest.mark.parametrize(("idle", "barred", "waits"), [([], None, True), (["session-1"], None, False),
                                                       ([], object(), False)])
async def test_the_pull_says_work_waits_only_when_nothing_bars_the_pool_and_no_lane_is_idle(
        monkeypatch, idle, barred, waits):
    from app.jobsearch.pool import pull
    from app.jobsearch.work import dispatcher

    async def bar(session, owner, question, now=None):
        return barred

    async def idle_runners(session, owner, now=None):
        return idle

    async def look(reader):
        return None  # work for a free session waits already

    seen = []
    monkeypatch.setattr(availability, "barred", bar)
    monkeypatch.setattr(dispatcher, "idle_runners", idle_runners)
    monkeypatch.setattr(sessions, "note_wait", lambda owner, waiting, now=None: seen.append(waiting))
    async with db.session_factory()() as session:
        assert await pull.start_next(session, OWNER, look) is False
    assert seen == [waits]


async def test_idle_minutes_count_only_the_ticked_time_that_has_passed_and_every_runner_that_worked(monkeypatch):
    """Found 2026-12-08 (bug hunt 3): the window was the whole day's ticked time, hours not yet come included, for one
    session, against a busy sum over every runner."""
    from tests.support import pin_clock

    pin_clock(monkeypatch, datetime(2026, 12, 3, 4, 0, tzinfo=UTC), "UTC")  # 3 of the grid's 6 ticked hours have passed
    day_tally.add(DAY, "lane:session-1:busy_s", 1800)
    door = (await _figure()).door
    assert door["lanes"]["idle_minutes"] == 150.0, "180 minutes passed, 30 busy"
    day_tally.add(DAY, "lane:session-2:busy_s", 3600)
    door = (await _figure()).door
    assert door["lanes"]["busy_minutes"] == 90.0
    assert door["lanes"]["idle_minutes"] == 270.0, "two runners worked: 2 x 180 minutes passed, 90 busy"
