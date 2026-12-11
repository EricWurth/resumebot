"""The Research employers look keeps to its ticked hours inside a round, not only between rounds (the 2026-12-11 night
review: a round begun at 00:4x went on to 01:05; docs/PRD.md 25.14b). Made-up hosts, an injected clock, no network."""

from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from app import db
from app.jobsearch.employers import resolve
from app.jobsearch.missions import catch_up
from app.jobsearch.models import Employer
from app.jobsearch.profile import schema
from app.jobsearch.work import hours
from app.settings import settings
from tests.jobsearch import test_look_for_system as look_tests
from tests.jobsearch.example_world import example_world  # noqa: F401
from tests.jobsearch.test_look_for_system import _employer
from tests.support import OWNER, pin_clock, save_settings

browser = look_tests.browser  # the page-browser fake of the look tests
pytestmark = pytest.mark.usefixtures("example_world")


@pytest.fixture(autouse=True)
def owner_in_utc(monkeypatch):
    monkeypatch.setattr(settings, "timezone", "UTC")


def _at(hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 11, 20, hour, minute, tzinfo=UTC)


def _clock_of_the_grids(monkeypatch, moment: datetime) -> None:
    """The suite's grids read a ticked hour whenever no time is given (`tests/conftest.py`); this test is about the
    hour, so the grid is asked the moment given here."""
    real = hours.in_ticked
    monkeypatch.setattr(hours, "in_ticked", lambda s, mission, now=None: real(s, mission, now or moment))


async def test_a_round_stops_after_its_current_look_once_the_hour_is_no_longer_ticked(js, monkeypatch, browser):
    pin_clock(monkeypatch, _at(8, 50), "UTC")
    _clock_of_the_grids(monkeypatch, _at(8, 50))
    await save_settings(OWNER, run_hours={"research_employers": schema.grid_of([8])})
    asked: list[str] = []

    async def page_of(url):
        asked.append(url)
        _clock_of_the_grids(monkeypatch, _at(9, 1))  # the first page takes the round past the end of hour 8
        return url, [], None, "<html>nothing here</html>", 200

    monkeypatch.setattr(resolve, "_page_of", page_of)
    async with db.session_factory()() as session:
        await _employer(session, "Alpha Co", "https://careers.a.example/jobs")
        await _employer(session, "Bravo Co", "https://careers.b.example/jobs")
        await session.commit()
    await catch_up._free_look_round(OWNER)  # the loop's next ask of the gate ends it; the round itself must stop
    assert len(asked) == 1, "the look in flight finished and no other page was opened"
    async with db.session_factory()() as session:
        rows = (await session.scalars(select(Employer))).all()
        assert len([e for e in rows if resolve.LOOK in (e.sources or {})]) == 1


async def test_a_page_waiting_for_its_turn_is_not_opened_when_the_hour_ends_during_the_wait(js, monkeypatch, browser):
    from app.jobsearch.browser import code as bc
    pin_clock(monkeypatch, _at(8, 59), "UTC")
    _clock_of_the_grids(monkeypatch, _at(8, 59))
    await save_settings(OWNER, run_hours={"research_employers": schema.grid_of([8])})
    asked: list[str] = []

    async def gap(session, owner, url):
        return 90.0  # the natural pace asks a wait before the page

    async def sleep(seconds):
        _clock_of_the_grids(monkeypatch, _at(9, 1))  # the wait carries the round past the end of hour 8

    async def page_of(url):
        asked.append(url)
        return url, [], None, "<html>nothing here</html>", 200

    monkeypatch.setattr(resolve, "_page_gap", gap)
    monkeypatch.setattr(bc, "sleep", sleep)
    monkeypatch.setattr(resolve, "_page_of", page_of)
    async with db.session_factory()() as session:
        await _employer(session, "Alpha Co", "https://careers.a.example/jobs")
        await session.commit()
    await catch_up._free_look_round(OWNER)
    assert asked == [], "the hour ended while the page waited: no page was opened"
    async with db.session_factory()() as session:
        rows = (await session.scalars(select(Employer))).all()
        assert not [e for e in rows if resolve.LOOK in (e.sources or {})], "the employer is left for a later hour"


async def test_a_round_stops_after_its_current_look_when_search_activity_is_paused(js, monkeypatch, browser):
    from app.jobsearch.work import schedule_gate
    pin_clock(monkeypatch, _at(8, 50), "UTC")
    _clock_of_the_grids(monkeypatch, _at(8, 50))
    await save_settings(OWNER, run_hours={"research_employers": schema.grid_of([8])})
    asked: list[str] = []

    async def page_of(url):
        asked.append(url)
        async with db.session_factory()() as session:  # the owner presses Pause during the first page
            await schedule_gate.pause(session, OWNER)
            await session.commit()
        return url, [], None, "<html>nothing here</html>", 200

    monkeypatch.setattr(resolve, "_page_of", page_of)
    async with db.session_factory()() as session:
        await _employer(session, "Alpha Co", "https://careers.a.example/jobs")
        await _employer(session, "Bravo Co", "https://careers.b.example/jobs")
        await session.commit()
    await catch_up._free_look_round(OWNER)
    assert len(asked) == 1, "the look in flight finished and no other page was opened"
