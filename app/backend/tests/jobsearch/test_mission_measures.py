"""3.0.0 (docs/PRD.md 25.14): analysis a pool session does outside a mission run counts as hours Analyse the finds ran.
Made-up rows, an injected clock, no network."""

from datetime import UTC, date, datetime

import pytest

from app import db
from app.jobsearch.missions import measures, record
from app.jobsearch.pool import pull
from app.jobsearch.work import day_tally
from tests.jobsearch.test_pool_pull import _nothing_paused, _research_employer_and_rank_work_waits
from tests.support import OWNER, pin_clock, save_settings

NOW = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)
DAY = date(2026, 12, 8)


@pytest.fixture(autouse=True)
def _fresh(js, monkeypatch):
    pin_clock(monkeypatch, NOW, "UTC")
    day_tally.reset()
    record.forget_skips()
    yield
    day_tally.reset()
    record.forget_skips()


async def test_a_role_the_pool_starts_for_analysis_marks_its_hour_as_analyse_the_finds_work():
    await _research_employer_and_rank_work_waits()
    async with db.session_factory()() as session:
        assert await pull.start_next(session, OWNER, _nothing_paused) is True  # the role's research comes first
        await session.commit()
    marked = {c for part in day_tally._sets.values() for c in part.get("ran:analyse_finds", set())}
    assert len(marked) == 1


async def test_tallied_analysis_hours_show_as_ran_hours_with_no_mission_run():
    await save_settings(OWNER, run_hours={"analyse_finds": {"tue": list(range(24))}})
    for hour in (3, 4, 5):
        day_tally.member(DAY, "ran:analyse_finds", NOW.replace(hour=hour).isoformat())
    async with db.session_factory()() as session:
        got = (await measures.today(session, OWNER, NOW))[record.ANALYSE]
    assert got["ran_hours"] == 3
