"""The other callers of the careers-page look keep to their grid inside a look, not only when they start (the
2026-12-11 night review: a look pass went on past the end of its ticked hour; docs/PRD.md 25.14, 25.14b): the catch-up's
look for job systems and the research's board search stop at the wait for the page's turn when the Research employers
hour ended meanwhile. The page waits 90 seconds for its turn and the clock passes the hour's end during that wait.
Made-up hosts, an injected clock, no network."""

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app import db
from app.jobsearch.employers import resolve
from app.jobsearch.missions import catch_up
from app.jobsearch.profile import schema
from app.jobsearch.research import employer as research_employer
from app.jobsearch.work import hours
from app.settings import settings
from tests.jobsearch import test_look_for_system as look_tests
from tests.jobsearch.example_world import example_world  # noqa: F401
from tests.jobsearch.test_look_for_system import _employer
from tests.support import OWNER, pin_clock, save_settings

browser = look_tests.browser
pytestmark = pytest.mark.usefixtures("example_world")


@pytest.fixture(autouse=True)
def owner_in_utc(monkeypatch):
    monkeypatch.setattr(settings, "timezone", "UTC")


def _at(hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 11, 20, hour, minute, tzinfo=UTC)


def _clock_of_the_grids(monkeypatch, moment: datetime) -> None:
    real = hours.in_ticked
    monkeypatch.setattr(hours, "in_ticked", lambda s, mission, now=None: real(s, mission, now or moment))


async def _wait_carries_past_the_hour(monkeypatch) -> list[str]:
    from app.jobsearch.browser import code as bc
    pin_clock(monkeypatch, _at(8, 59), "UTC")
    _clock_of_the_grids(monkeypatch, _at(8, 59))
    await save_settings(OWNER, run_hours={"research_employers": schema.grid_of([8])})
    asked: list[str] = []

    async def gap(session, owner, url):
        return 90.0

    async def sleep(seconds):
        _clock_of_the_grids(monkeypatch, _at(9, 1))

    async def page_of(url):
        asked.append(url)
        return url, [], None, "<html>nothing here</html>", 200

    monkeypatch.setattr(resolve, "_page_gap", gap)
    monkeypatch.setattr(bc, "sleep", sleep)
    monkeypatch.setattr(resolve, "_page_of", page_of)
    return asked


async def test_the_catch_ups_look_opens_no_page_when_the_hour_ends_during_the_wait(js, monkeypatch, browser):
    asked = await _wait_carries_past_the_hour(monkeypatch)
    async with db.session_factory()() as session:
        rows = [await _employer(session, "Alpha Co", "https://careers.a.example/jobs")]
        st = {"boards": {"looked": [], "before": []}, "employers": []}

        async def entry(s, data):
            return SimpleNamespace(owner=OWNER)

        async def unknown(s, state):
            return rows

        async def found(s, state):
            return 0

        monkeypatch.setattr(catch_up, "_entry", entry)
        monkeypatch.setattr(catch_up, "state_of", lambda e: st)
        monkeypatch.setattr(catch_up, "_unknown", unknown)
        monkeypatch.setattr(catch_up, "_found", found)
        monkeypatch.setattr(catch_up, "save", lambda e, s, **k: None)
        await catch_up._action_boards(session, None, {})
    assert asked == [], "the hour ended while the page waited: no page was opened"


async def test_the_researchs_look_opens_no_page_when_the_hour_ends_during_the_wait(js, monkeypatch, browser):
    asked = await _wait_carries_past_the_hour(monkeypatch)
    async with db.session_factory()() as session:
        e = await _employer(session, "Alpha Co", "https://careers.a.example/jobs")
        await research_employer._find_board(session, OWNER, e)
    assert asked == [], "the hour ended while the page waited: no page was opened"
