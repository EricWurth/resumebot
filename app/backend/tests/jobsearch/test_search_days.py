"""What the days of the week mean now that "When it runs" replaced the days to search (PRD 25.10): the schedule's own
starts follow each mission's grid (`test_schedule_gates.py`); here, a Saturday is a day like any other (the default
grids tick every day), a day whose row of the Read in your browser grid has no ticked hour offers the code worker
nothing, and the owner's Run now works whatever the grids say. The clock is injected; everything here is made up."""

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from app import db
from app.jobsearch import actors
from app.jobsearch.browser import queue as bq
from app.jobsearch.browser import takeable
from app.jobsearch.missions import boards_night
from app.jobsearch.missions import core as missions
from app.jobsearch.models import Mission
from app.jobsearch.profile.schema import WEEKDAYS
from app.settings import settings
from tests.builders import browser_world
from tests.support import DEFAULT_OWNER as OWNER
from tests.support import load_profile, save_settings


@pytest.fixture(autouse=True)
def _new_york(monkeypatch):
    monkeypatch.setattr(settings, "timezone", "America/New_York")


def _at(day: int, hour: int, minute: int = 0, today: date | None = None) -> datetime:
    """An instant that is this local time in the test zone on a day counted from the Saturday at least a week after
    today, so it is always after the moment the fixtures are made (the dates were fixed in 2026 until the Saturday
    they named passed, 2026-12-05): `SAT` is that Saturday, `SUN` the day after, `FRI` the day before."""
    zone = ZoneInfo("America/New_York")
    today = today or datetime.now(zone).date()
    saturday = today + timedelta(days=7 + (5 - today.weekday()) % 7)
    return datetime.combine(saturday + timedelta(days=day), time(hour, minute), zone).astimezone(UTC)


SAT, SUN, MON, FRI, TUE = 0, 1, 2, -1, 3


async def _mission(session, key: str) -> Mission:
    """The mission, with the made-up profile loaded first (it saves the settings too)."""
    await load_profile(session, OWNER)
    await missions.ensure(session, OWNER)
    return await session.scalar(select(Mission).where(Mission.owner == OWNER, Mission.key == key))


def _due_only(mission_id):
    async def due(session, mission, now=None):
        return mission.id == mission_id

    return due


async def test_the_default_runs_the_scheduled_read_on_a_saturday_too(js, monkeypatch):
    started: list = []
    monkeypatch.setattr(boards_night, "start_in_background", lambda *a: started.append(a))
    async with db.session_factory()() as session:
        read = await _mission(session, missions.record.READ)
        monkeypatch.setattr(missions, "due", _due_only(read.id))
        await missions.schedule_pass(session, OWNER, now=_at(SAT, 2))
        await session.commit()
    assert len(started) == 1


async def test_the_owners_run_now_works_on_a_saturday(js, monkeypatch):
    started: list = []
    monkeypatch.setattr(boards_night, "start_in_background", lambda *a: started.append(a))
    async with db.session_factory()() as session:
        read = await _mission(session, missions.record.READ)
        await session.commit()
        await save_settings(run_hours={"read_boards": {d: [] for d in WEEKDAYS}})  # no hour of any day is ticked
        ran = await missions.run_now(session, OWNER, read, by=actors.YOU)
        await session.commit()
    assert ran.run["outcome"] == "running" and len(started) == 1


async def test_the_code_worker_takes_no_item_and_nothing_waits_for_a_worker_on_a_day_the_grid_leaves_empty(js):
    """Old: a day that was not a search day closed the queue (`is_search_day`). New (PRD 25.10): the day's own row of
    the Read in your browser grid decides; a day with no ticked hour offers nothing and holds no backlog."""
    await browser_world(extra_sites=False)
    async with db.session_factory()() as session:
        await bq.refresh(session, OWNER)
        await session.commit()
    now = _at(SAT, 3)  # a night, after the fixtures were made
    answers = {}
    for day in (True, False):
        await save_settings(run_hours={"read_browser": {d: list(range(24)) if day else [] for d in WEEKDAYS}})
        async with db.session_factory()() as session:
            answers[day] = (await takeable.ask(session, takeable.Taker.session(OWNER, takeable.WORKER), now),
                            (await takeable.backlog(session, OWNER, takeable.WORKER, now)).count)
    assert answers[True][0] and answers[True][1] > 0
    assert answers[False] == ([], 0)


@pytest.mark.parametrize("weekday", range(7))
def test_the_saturday_the_tests_name_is_a_saturday_a_week_or_more_ahead_whatever_day_the_suite_runs(weekday):
    """Found in the nightly check of 2026-12-05 (fixed dates, passed that Saturday): the day is counted from the
    Saturday at least a week ahead of today, so it is a Saturday and in the future on each day of the week."""
    today = date(2026, 12, 7) + timedelta(days=weekday)  # a Monday, then each day after it
    assert today.weekday() == weekday
    saturday = _at(SAT, 12, today=today).astimezone(ZoneInfo("America/New_York"))
    assert saturday.weekday() == 5 and (saturday.date() - today).days >= 7
    assert _at(SUN, 12, today=today).astimezone(ZoneInfo("America/New_York")).weekday() == 6
