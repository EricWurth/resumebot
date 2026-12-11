"""The mission "Open my apply tabs" (path 18, PRD 25.10): Go by the clock, once in each ticked hour of its own grid (the
owner, 2026-11-28: the apply tabs get a grid of their own, empty until he ticks a cell), off when switched off, and
quiet when nothing is in Ready to Launch. Go itself (`apply_go.start`, which runs in the background) is a stand-in
here."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app import db
from app.jobsearch.browser import go as apply_go
from app.jobsearch.missions import core as missions
from app.jobsearch.missions import start_offset
from app.jobsearch.models import Mission, MissionRun, Opportunity
from app.jobsearch.profile import store as profile_store
from app.jobsearch.profile.schema import default_run_hours, grid_of
from app.settings import settings
from tests.builders import counted
from tests.support import OWNER, load_profile, save_settings

DAY = (2026, 10, 7)
#: The clock a run stamps its start with (`missions.start`): the time of the pass in hand.
CLOCK = [datetime(2026, 10, 7, tzinfo=UTC)]


def at(hour: int, minute: int, day: tuple = DAY) -> datetime:
    return datetime(*day, hour, minute, tzinfo=UTC)


@pytest.fixture
def went(monkeypatch):
    """Go's background start, counting its calls; `ready` is whether Ready to Launch holds a role."""
    monkeypatch.setattr(settings, "timezone", "UTC")
    monkeypatch.setattr(missions, "utc_now", lambda: CLOCK[0])
    monkeypatch.setattr(start_offset, "draw", lambda: 0)  # the hour's draw of minutes after its top: none
    calls = {"count": 0, "ready": True}

    async def start(owner):
        calls["count"] += 1
        return {}

    monkeypatch.setattr(apply_go, "start", start)
    return calls


async def _made(state: str = "on", ready: bool = True, ticked: tuple = (6,)) -> None:
    """The missions, with the apply tabs' one last counted the day before at noon, and `ticked` its grid's hours."""
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        await session.commit()
    await save_settings(OWNER, run_hours={missions.GO: grid_of(ticked)})
    async with db.session_factory()() as session:
        await missions.ensure(session, OWNER)
        if ready and await session.scalar(select(Opportunity.id).where(Opportunity.owner == OWNER)) is None:
            session.add(Opportunity(owner=OWNER, slug="a", company="Firm a", title="Lead", match_key="firm a|lead",
                                    status="ready_to_launch", origin="scout", **counted()))
        mission = await session.scalar(select(Mission).where(Mission.owner == OWNER, Mission.key == missions.GO))
        mission.checked_at, mission.state = at(12, 0, (2026, 10, 6)), state
        await session.commit()


async def _pass(now: datetime) -> list[MissionRun]:
    CLOCK[0] = now
    async with db.session_factory()() as session:
        await missions.schedule_pass(session, OWNER, now=now)
        await session.commit()
        mission = await session.scalar(select(Mission).where(Mission.owner == OWNER, Mission.key == missions.GO))
        return list((await session.scalars(select(MissionRun).where(MissionRun.mission_id == mission.id))).all())


async def test_it_is_made_on_with_its_old_clock_time_and_a_grid_of_its_own_that_is_empty(js):
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        await session.commit()
    await save_settings(OWNER, run_hours=default_run_hours())  # the made-up profile ticks every hour
    async with db.session_factory()() as session:
        await missions.ensure(session, OWNER)
        row = await session.scalar(select(Mission).where(Mission.key == missions.GO))
        settings_ = (await profile_store.current(session, OWNER)).settings
    assert (row.state, row.schedule, row.name) == ("on", {"kind": "daily", "at": "06:30"}, "Open my apply tabs")
    assert settings_.run_hours[missions.GO] == grid_of([]), "apply tabs are off until the owner ticks a cell"


async def test_it_runs_go_in_a_ticked_hour_and_not_a_minute_before(js, went):
    await _made()
    assert await _pass(at(5, 59)) == [] and went["count"] == 0
    runs = await _pass(at(6, 0))
    assert went["count"] == 1
    assert [(r.outcome, r.started_by) for r in runs] == [("done", "schedule")]
    assert runs[0].summary.startswith("Started Launch in Browser: it builds the packets and opens each tab")


async def test_it_runs_once_in_each_ticked_hour_and_not_in_an_hour_that_is_not_ticked(js, went):
    await _made(ticked=(6, 14))
    await _pass(at(6, 0))
    await _pass(at(6, 35))
    await _pass(at(10, 0))
    assert went["count"] == 1, "once in the hour, and none in an hour nobody ticked"
    await _pass(at(14, 5))
    assert went["count"] == 2, "each ticked hour is its own run"
    await _pass(at(6, 0, (2026, 10, 8)))
    assert went["count"] == 3


async def test_an_empty_grid_never_runs_it_and_a_late_pass_in_the_hour_is_the_hours_run(js, went):
    await _made(ticked=())
    await _pass(at(6, 30))
    assert went["count"] == 0, "nothing ticked: the apply tabs are off"
    await _made(ticked=(6,))
    await _pass(at(6, 40))
    assert went["count"] == 1, "the pass that came late in the hour still runs it"


async def test_the_minutes_after_the_hours_top_are_the_days_draw(js, went, monkeypatch):
    monkeypatch.setattr(start_offset, "draw", lambda: 25)
    await _made()
    await _pass(at(6, 24))
    assert went["count"] == 0
    await _pass(at(6, 25))
    assert went["count"] == 1


async def test_switched_off_it_does_not_run(js, went):
    await _made(state="paused")
    assert await _pass(at(6, 0)) == [] and went["count"] == 0


async def test_an_empty_ready_to_launch_does_nothing_quietly(js, went):
    await _made(ready=False)
    assert await _pass(at(6, 0)) == []
    assert went["count"] == 0, "nothing in Ready to Launch: Go is not started"
    assert await _pass(at(6, 31)) == [] and went["count"] == 0, "and it is not tried again that hour"


def test_peak_hours_never_hold_it():
    assert not missions.kind_of(missions.GO).needs_claude


def test_a_mission_made_in_the_afternoon_first_runs_the_next_morning():
    seed = missions.kind_of(missions.GO).first(None)
    now = at(14, 0)
    assert missions.next_time(seed.schedule, now, now) == now + timedelta(hours=16, minutes=30)
