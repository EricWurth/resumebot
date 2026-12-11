"""What the Schedule tab asks of the server beyond the settings (docs/PRD.md 25.10): the cells of the week that overlap
Claude's peak window, in the owner's own hours. The page greys them only while "Avoid Claude's peak hours" is on. The
clock is the real one; the made-up settings put the owner in Pacific time, where the window is simply 5 to 11 on
weekdays."""

import pytest

from app.jobsearch.profile.schema import WEEKDAYS
from app.settings import settings
from tests.support import save_settings

URL = "/api/v1/profile/schedule"


@pytest.fixture(autouse=True)
def _pacific(monkeypatch):
    monkeypatch.setattr(settings, "timezone", "America/Los_Angeles")


async def test_the_peak_cells_are_the_weekday_hours_of_the_window_in_the_owners_zone(client):
    await save_settings(peak_zone="America/Los_Angeles", peak_start="05:00", peak_end="11:00")
    got = await client.get(URL)
    assert got.status_code == 200, got.text
    cells = got.json()["peak_cells"]
    assert list(cells) == list(WEEKDAYS)
    for day in WEEKDAYS[:5]:
        assert cells[day] == [5, 6, 7, 8, 9, 10], day
    assert cells["sat"] == [] and cells["sun"] == [], "Anthropic publishes peak hours for weekdays only"


async def test_a_window_that_starts_part_way_into_an_hour_marks_that_hour_a_peak_cell(client):
    await save_settings(peak_zone="America/Los_Angeles", peak_start="05:30", peak_end="10:15")
    cells = (await client.get(URL)).json()["peak_cells"]
    assert cells["mon"] == [5, 6, 7, 8, 9, 10], "any overlap makes the cell a peak cell"


# --- the next run of a once-an-hour mission (docs/PRD.md 25.14) ---------------------------------------------------


async def test_the_next_run_of_a_once_an_hour_mission_is_the_next_ticked_hour_after_the_one_it_ran_in(
        js, monkeypatch):
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import select

    from app import db
    from app.jobsearch.missions import core as missions
    from app.jobsearch.models import Mission, MissionRun
    from app.jobsearch.profile.schema import grid_of
    from tests.support import DEFAULT_OWNER as OWNER
    from tests.support import load_profile

    monkeypatch.setattr(settings, "timezone", "UTC")
    five_thirty = datetime(2026, 11, 25, 5, 30, tzinfo=UTC)
    monkeypatch.setattr(missions, "utc_now", lambda: five_thirty)
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        await session.commit()
    await save_settings(OWNER, run_hours={"read_mail": grid_of([5, 17])})
    async with db.session_factory()() as session:
        await missions.ensure(session, OWNER)
        mail = await session.scalar(select(Mission).where(Mission.owner == OWNER, Mission.key == missions.READ_MAIL))
        mail.state = "on"
        mail.checked_at = five_thirty - timedelta(days=2)
        started = five_thirty.replace(minute=10)
        session.add(MissionRun(owner=OWNER, mission_id=mail.id, started_by="schedule", started_at=started,
                               outcome="done", summary="", started={}, ended_at=started))
        await session.flush()
        shown = await missions.view(session, mail)
        next_run = datetime.fromisoformat(shown["next_run_at"])
        assert next_run == five_thirty.replace(hour=17, minute=0), "5 AM has run: the next ticked hour is 5 PM, not now"
        mail.schedule = {"kind": "on_demand"}
        assert (await missions.view(session, mail))["next_run_at"] is None, "an on-demand mission has no next run"
        mail.schedule = {"kind": "after", "mission": missions.READ}
        assert (await missions.view(session, mail))["next_run_at"] is None
        await session.rollback()
