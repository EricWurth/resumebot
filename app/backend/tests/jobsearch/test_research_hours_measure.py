"""Research employers' hours run and the careers-look backlog count the catch-up loop's work (docs/PRD.md 28.8c, 25.14):
the catch-up is opened as an IMPORT run under Analyse the finds, so its hours belong to Research employers, and the
employers still wanting a look are reported in `left`. Made-up rows, an injected clock, no network."""

from datetime import UTC, date, datetime

import pytest

from app import db
from app.jobsearch.employers import resolve
from app.jobsearch.fetch import host_stops
from app.jobsearch.missions import core as missions
from app.jobsearch.missions import measures, record
from app.jobsearch.owner_actions import runner
from app.jobsearch.work import day_tally
from tests.jobsearch.example_world import example_world  # noqa: F401
from tests.jobsearch.test_look_for_system import _employer
from tests.support import OWNER, pin_clock, save_settings

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)  # a Thursday, noon
DAY = date(2026, 12, 3)
ALL_HOURS = list(range(24))

pytestmark = pytest.mark.usefixtures("example_world")


@pytest.fixture(autouse=True)
def _fresh(js, monkeypatch):
    pin_clock(monkeypatch, NOW, "UTC")
    day_tally.reset()
    record.forget_skips()
    yield
    day_tally.reset()
    record.forget_skips()


async def _catch_up_run(began: datetime, ended: datetime | None, key: str = record.ANALYSE) -> None:
    async with db.session_factory()() as session:
        await missions.ensure(session, OWNER)
        by = record.IMPORT if key == record.ANALYSE else "schedule"
        entry = await missions.open_run(session, OWNER, key, started_by=by, started={}, summary="", at=began)
        if ended is not None:
            entry.outcome, entry.ended_at = "done", ended
        await session.commit()


async def _summary() -> dict:
    async with db.session_factory()() as session:
        return (await runner.read(session, OWNER, "night.summary", {"night": "2026-12-03"}))["result"]


async def test_a_catch_up_run_counts_as_hours_research_employers_ran():
    await save_settings(OWNER, run_hours={"research_employers": {"thu": ALL_HOURS}})
    await _catch_up_run(NOW.replace(hour=1), NOW.replace(hour=3, minute=57))
    got = (await _summary())["missions_held"][record.RESEARCH]
    assert got["ran_hours"] == 3 and got["did_not_run_hours"] == got["ticked_hours"] - 3


async def test_a_catch_up_run_still_going_counts_up_to_now():
    await save_settings(OWNER, run_hours={"research_employers": {"thu": ALL_HOURS}})
    await _catch_up_run(NOW.replace(hour=10), None)
    async with db.session_factory()() as session:
        got = (await measures.today(session, OWNER, NOW))[record.RESEARCH]
    assert got["ran_hours"] == 3  # the 10, 11 and 12 o'clock cells


async def test_a_catch_up_run_adds_no_hours_to_analyse_the_finds():
    await save_settings(OWNER, run_hours={"analyse_finds": {"thu": ALL_HOURS}})
    await _catch_up_run(NOW.replace(hour=1), NOW.replace(hour=3, minute=57))
    got = (await _summary())["missions_held"].get(record.ANALYSE) or {}
    assert got.get("ran_hours", 0) == 0


async def test_the_runs_list_still_shows_the_catch_up_beside_the_missions_runs():
    await save_settings(OWNER, run_hours={"research_employers": {"thu": ALL_HOURS}})
    await _catch_up_run(NOW.replace(hour=1), NOW.replace(hour=2))
    runs = (await _summary())["runs"]
    assert [(r["mission"], r["started_by"]) for r in runs] == [(record.ANALYSE, record.IMPORT)]


async def test_left_counts_the_employers_still_wanting_a_careers_look(monkeypatch):
    real = host_stops.stopped_reason
    monkeypatch.setattr(host_stops, "stopped_reason",
                        lambda url, now=None: "a refusal" if "stopped.example" in url else real(url, now))
    day_tally.add(DAY, "pb:catch_up:looks", 1)  # the day recorded something
    async with db.session_factory()() as session:
        await _employer(session, "Wants Co", "https://careers.wants.example/jobs")
        await _employer(session, "Stopped Co", "https://careers.stopped.example/jobs")
        looked = await _employer(session, "Looked Co", "https://careers.looked.example/jobs")
        looked.sources = {resolve.LOOK: {"careers_url": looked.careers_url, "found": False}}
        await _employer(session, "No Page Co", None)
        gated = await _employer(session, "Gated Co", "https://careers.gated.example/jobs")
        gated.gated = True
        await session.commit()
    assert (await _summary())["left"]["employers"] == {"wanting_look": 1}


async def test_left_says_none_for_a_day_that_recorded_nothing():
    got = await _summary()
    assert got["left"]["employers"] == {"wanting_look": None}


async def test_followup_hours_run_come_from_code_only_items_settled_with_no_mission_run():
    await save_settings(OWNER, run_hours={"followup": {"thu": list(range(1, 8))}})
    for hour in (1, 2, 3):  # what `browser/handback.py` keeps when a code-only item settles
        day_tally.member(DAY, "ran:followup", NOW.replace(hour=hour, minute=30).replace(minute=0).isoformat())
    got = (await _summary())["missions_held"][record.FOLLOWUP]
    assert got["ticked_hours"] == 7 and got["ran_hours"] == 3 and got["did_not_run_hours"] == 4


async def test_research_hours_run_come_from_the_employer_step_and_the_careers_look_with_no_mission_run():
    """2.56.0 (PRD 25.14): the pool's employer step and a careers-page look mark their hour in `ran:research_employers`,
    so ran_hours is not 0 on a night the work ran with no catch-up open."""
    from app.jobsearch.research import employer as employer_research

    await save_settings(OWNER, run_hours={"research_employers": {"thu": [10, 11, 12]}})
    for hour in (10, 11):
        employer_research.tally_hour(NOW.replace(hour=hour, minute=30))
    got = (await _summary())["missions_held"][record.RESEARCH]
    assert got["ticked_hours"] == 3 and got["ran_hours"] == 2 and got["did_not_run_hours"] == 1


async def test_an_hour_worked_outside_the_ticked_hours_is_not_counted_as_ran():
    from app.jobsearch.research import employer as employer_research

    await save_settings(OWNER, run_hours={"research_employers": {"thu": [10]}})
    employer_research.tally_hour(NOW.replace(hour=4))
    got = (await _summary())["missions_held"][record.RESEARCH]
    assert got["ticked_hours"] == 1 and got["ran_hours"] == 0


async def test_a_read_in_your_browser_run_open_for_hours_counts_only_the_hour_it_began_in():
    """2.56.0 (PRD 25.14): an idle run left open across 3 hours with one hand-back in the first counts 1 hour."""
    await save_settings(OWNER, run_hours={"read_browser": {"thu": ALL_HOURS}})
    await _catch_up_run(NOW.replace(hour=8), NOW.replace(hour=10, minute=30), key=record.BROWSER)
    async with db.session_factory()() as session:
        await missions.ensure(session, OWNER)
    day_tally.member(DAY, "ran:read_browser", NOW.replace(hour=8).isoformat())
    got = (await _summary())["missions_held"][record.BROWSER]
    assert got["ran_hours"] == 1
