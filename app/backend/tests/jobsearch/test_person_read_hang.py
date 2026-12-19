"""A page-browser call that never answers must not hold a board visit for hours (2026-12-16: one visit logged
`board.page_date` and nothing more for 3 h 34 min while it held its job system's lease). Every browser await of the
person visit is bounded, the visit has one overall limit, and a visit cut this way keeps the rows it has, counts as no
refusal and spends no try. Fake pages only: no browser."""

import asyncio
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app import db
from app.jobsearch import adapters
from app.jobsearch.browser import camoufox
from app.jobsearch.browser.recipes import person, tab_backend
from app.jobsearch.models import Employer, JobPosting
from app.jobsearch.postings import index as postings
from tests.jobsearch import test_person_read as base
from tests.jobsearch.camoufox_fakes import Context, Tab, _driver
from tests.jobsearch.test_person_read import Adapter, FakeTab, _fetch, _marked, _target
from tests.support import EXAMPLE_SYSTEM, OWNER

world = base.world
FEW = 0.05


async def _never(*_a, **_k):
    await asyncio.Event().wait()


def _quick(monkeypatch, step=FEW, visit=60.0):
    monkeypatch.setattr(person, "STEP_SECONDS", step, raising=False)
    monkeypatch.setattr(person, "VISIT_SECONDS", visit, raising=False)
    monkeypatch.setattr(tab_backend, "STEP_SECONDS", step, raising=False)


async def _refresh(monkeypatch):
    adapter = Adapter()
    monkeypatch.setattr(adapters, "ADAPTERS", {EXAMPLE_SYSTEM: adapter})
    await _target("Director of Programs")
    async with db.session_factory()() as session:
        await _marked(session, adapter)
        done = await asyncio.wait_for(postings.refresh(session, OWNER, _fetch(), now=base.NIGHT), 5)
        await session.commit()
    return done


async def _stored() -> tuple[set[str], Employer]:
    async with db.session_factory()() as session:
        rows = {p.ext_id for p in (await session.scalars(select(JobPosting))).all()}
        return rows, (await session.scalars(select(Employer))).one()


async def test_page_tools_that_get_no_answer_to_a_script_or_a_wheel_turn_give_up(monkeypatch):
    """Old: `PageTools.call` awaited the page for ever. New: a `StepTimeout` after the step limit."""
    _quick(monkeypatch)
    page = SimpleNamespace(evaluate=_never, mouse=SimpleNamespace(wheel=_never))
    tools = tab_backend.PageTools(page)
    for call in (tools.call("Runtime.evaluate", {"expression": "1"}),
                 tools.call("Input.dispatchMouseEvent", {"type": "mouseWheel", "deltaY": 5})):
        with pytest.raises(tab_backend.StepTimeout):
            await asyncio.wait_for(call, 3)


async def test_a_back_that_never_returns_ends_the_visit_with_the_rows_it_has_and_spends_no_try(js, monkeypatch, world):
    _quick(monkeypatch)
    monkeypatch.setattr(base.FakePage, "go_back", _never)
    done = await _refresh(monkeypatch)
    rows, employer = await _stored()
    assert rows == {"R1", "R2", "R3"}, "every row the results listed is stored"
    assert done["failed"] == 0 and employer.fetch_ok, "a cut visit is no failure, refusal or rest"
    assert "did not answer Back" in (employer.fetch_note or ""), "the note says why the visit ended"


async def test_a_click_that_never_returns_ends_the_visit_with_the_rows_listed(js, monkeypatch, world):
    _quick(monkeypatch)
    monkeypatch.setattr(base.FakeDriver, "click_row", _never)
    done = await _refresh(monkeypatch)
    rows, employer = await _stored()
    assert rows == {"R1", "R2", "R3"} and done["failed"] == 0 and employer.fetch_ok


async def test_a_settle_after_a_click_that_never_returns_ends_the_visit_with_the_rows_listed(js, monkeypatch, world):
    _quick(monkeypatch)
    real = base.FakeDriver.settle
    calls = []

    async def settle(self, page):
        calls.append(1)
        return await (real(self, page) if len(calls) == 1 else _never())  # the search's own settle answers

    monkeypatch.setattr(base.FakeDriver, "settle", settle)
    done = await _refresh(monkeypatch)
    rows, employer = await _stored()
    assert rows == {"R1", "R2", "R3"} and done["failed"] == 0 and employer.fetch_ok


async def test_an_enter_that_never_returns_before_any_row_is_listed_is_not_begun_and_spends_no_try(
        js, monkeypatch, world):
    _quick(monkeypatch)
    monkeypatch.setattr(base.FakePage, "press", _never)
    done = await _refresh(monkeypatch)
    rows, employer = await _stored()
    assert not rows and done["failed"] == 0, "no rows, no failure, no refusal: read again another day"
    assert not employer.fetch_note or "did not finish" not in employer.fetch_note


async def test_a_visit_that_runs_past_its_overall_limit_is_cut_and_keeps_its_rows(js, monkeypatch, world):
    _quick(monkeypatch, step=60.0, visit=0.3)
    monkeypatch.setattr(FakeTab, "scroll", _never_scroll)
    done = await _refresh(monkeypatch)
    rows, employer = await _stored()
    assert rows == {"R1", "R2", "R3"}
    assert done["failed"] == 0 and "did not finish" in (employer.fetch_note or "")


async def _never_scroll(self, sleep):
    await _never()


async def test_a_tab_that_will_not_close_is_let_go_so_the_browser_can_restart(tmp_path, monkeypatch):
    """Old: `put_back` awaited `page.close()` with no limit, so the read never left and the hourly restart (which waits
    for the last read to leave) never came."""
    monkeypatch.setattr(camoufox, "TAB_CLOSE_SECONDS", FEW, raising=False)
    context = Context()
    driver = _driver(tmp_path, context)
    monkeypatch.setattr(Tab, "close", _never)

    async def read() -> None:
        async with driver.tab() as page:
            assert page in driver._busy

    await asyncio.wait_for(read(), 3)  # old: never left
    assert not driver._busy


async def test_a_visit_that_waited_for_the_browsers_turn_longer_than_its_limit_still_reads(js, monkeypatch, world):
    """Old: the visit's clock began before the browser's turn, so a board that queued behind other visits was cut with
    nothing read ('did not finish'). New: the clock starts when the tab is open."""
    _quick(monkeypatch, step=60.0, visit=0.5)
    real = person.page_run._turn_at_the_browser

    def slow_turn(fetch):
        inner = real(fetch)

        class Late:
            async def __aenter__(self):
                await asyncio.sleep(0.8)  # longer than the whole visit limit
                return await inner.__aenter__()

            async def __aexit__(self, *exc):
                return await inner.__aexit__(*exc)

        return Late()

    monkeypatch.setattr(person.page_run, "_turn_at_the_browser", slow_turn)
    done = await _refresh(monkeypatch)
    rows, employer = await _stored()
    assert rows == {"R1", "R2", "R3"} and done["failed"] == 0
    assert "did not finish" not in (employer.fetch_note or "")
