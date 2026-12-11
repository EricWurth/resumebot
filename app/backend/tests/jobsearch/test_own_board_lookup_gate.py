"""The employer-board lookups start only in their grids' ticked hours (docs/PRD.md 25.10, 25.14: "nothing
scheduled runs outside ticked hours"): the own-site lookup the queue refresh starts (Follow up), and the research
step's look at an employer's careers page (Research employers). The owner's own start goes at any hour.
The clock is injected; everything is made up."""

import pytest

from app import db
from app.jobsearch.employers import core as employers
from app.jobsearch.employers import resolve
from app.jobsearch.missions.record import RESEARCH
from app.jobsearch.pool import core as pool
from app.jobsearch.postings import sourced as sourcing
from app.jobsearch.research import employer as research_employer
from app.jobsearch.work import day_tally, schedule_gate
from app.jobsearch.work import hours as night
from tests.support import OWNER, ticked_except


@pytest.fixture
def lookups(monkeypatch):
    calls: list[str] = []

    async def lookup_own_boards(owner):
        calls.append(owner)
        return 0

    monkeypatch.setattr(sourcing, "lookup_own_boards", lookup_own_boards)
    return calls


async def test_the_own_board_lookup_is_not_started_outside_the_follow_up_grid(js, monkeypatch, lookups):
    monkeypatch.setattr(night, "in_ticked", ticked_except("followup"))
    await sourcing._own_board_lookup_safely(OWNER)
    assert lookups == []


async def test_the_own_board_lookup_is_started_in_a_ticked_hour_of_the_follow_up_grid(js, monkeypatch, lookups):
    monkeypatch.setattr(night, "in_ticked", ticked_except())
    await sourcing._own_board_lookup_safely(OWNER)
    assert lookups == [OWNER]


async def test_the_own_board_lookup_is_not_started_while_search_activity_is_paused(js, monkeypatch, lookups):
    monkeypatch.setattr(night, "in_ticked", ticked_except())
    async with db.session_factory()() as session:
        await schedule_gate.pause(session, OWNER)
        await session.commit()
    await sourcing._own_board_lookup_safely(OWNER)
    assert lookups == []


async def test_the_own_board_lookup_goes_outside_the_grid_when_the_owner_started_the_queue(js, monkeypatch, lookups):
    monkeypatch.setattr(night, "in_ticked", ticked_except("followup"))
    async with db.session_factory()() as session:
        await pool.owner_started_mission(session, OWNER, "read_browser")
        await session.commit()
    await sourcing._own_board_lookup_safely(OWNER)
    assert lookups == [OWNER]


# --- the research step's look at a careers page ---------------------------------------------------------------------


@pytest.fixture
def looks(monkeypatch):
    seen: list[str] = []

    async def noop(*a, **k):
        return {}

    async def look(session, owner, limit=None, only=None, go_on=None):
        seen.append("look")
        return {"looked": 1}

    for name in ("from_links", "complete_boards", "from_pages", "find_by_search"):
        monkeypatch.setattr(resolve, name, noop)
    monkeypatch.setattr(resolve, "look", look)
    return seen


async def _owner_running(session, owner, kind, now=None):
    return True


async def _find(owner=OWNER) -> None:
    async with db.session_factory()() as session:
        employer = await employers.find_or_make(session, owner, "Acme Works")
        employer.careers_url = "https://careers.acme-works.test/"
        await research_employer._find_board(session, owner, employer)
        await session.commit()


async def test_a_research_step_does_not_load_a_careers_page_outside_the_research_grid(js, monkeypatch, looks):
    monkeypatch.setattr(night, "in_ticked", ticked_except(RESEARCH))  # Follow up stays ticked: it is not this gate
    await _find()
    assert looks == []


async def test_a_research_step_loads_a_careers_page_in_a_ticked_hour_of_the_research_grid(js, monkeypatch, looks):
    monkeypatch.setattr(night, "in_ticked", ticked_except("followup"))  # Follow up unticked: it is not this gate
    await _find()
    assert looks == ["look"]


async def test_a_research_step_does_not_load_a_careers_page_while_search_activity_is_paused(js, monkeypatch, looks):
    monkeypatch.setattr(night, "in_ticked", ticked_except())
    async with db.session_factory()() as session:
        await schedule_gate.pause(session, OWNER)
        await session.commit()
    await _find()
    assert looks == []


async def test_a_research_step_loads_a_careers_page_outside_the_grid_when_the_owner_started_research(
        js, monkeypatch, looks):
    monkeypatch.setattr(night, "in_ticked", ticked_except(RESEARCH))
    monkeypatch.setattr(pool, "owner_running", _owner_running)
    await _find()
    assert looks == ["look"]


@pytest.fixture
def tally():
    day_tally.reset()
    yield
    day_tally.reset()


def _marked() -> set:
    return {cell for part in day_tally._sets.values() for cell in part.get(research_employer.RAN_RESEARCH, set())}


async def test_a_research_steps_careers_look_marks_its_hour(js, monkeypatch, looks, tally):
    """R-RES-05: a look that loaded a page marks the hour as Research employers' work; one that loaded none, or one
    outside the grid (never made), marks nothing."""
    monkeypatch.setattr(night, "in_ticked", ticked_except("followup"))
    await _find()
    assert looks == ["look"] and len(_marked()) == 1


async def test_a_careers_look_that_loaded_nothing_marks_no_hour(js, monkeypatch, looks, tally):
    monkeypatch.setattr(night, "in_ticked", ticked_except("followup"))

    async def nothing_looked(session, owner, limit=None, only=None, go_on=None):
        return {"looked": 0}

    monkeypatch.setattr(resolve, "look", nothing_looked)
    await _find()
    assert _marked() == set()


async def test_a_careers_look_outside_the_research_grid_marks_no_hour(js, monkeypatch, looks, tally):
    monkeypatch.setattr(night, "in_ticked", ticked_except(RESEARCH))
    await _find()
    assert looks == [] and _marked() == set()
