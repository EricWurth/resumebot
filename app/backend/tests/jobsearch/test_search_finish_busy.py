"""A search's end that meets a busy database changes nothing and is tried again at the next look; it is not the search's
failure (found in the 2026-12-01 code review, night-read-05). One that meets a search another writer ended leaves it as
it is. Fakes only; synthetic data."""

import pytest
from sqlalchemy.exc import OperationalError

from app import db
from app.errors import Busy
from app.jobsearch import process
from app.jobsearch.missions import search_run as run
from app.jobsearch.models import SearchRun
from tests.support import OWNER, load_profile, reported


async def _open_search() -> object:
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        search = await run.start_round(session, OWNER, started_by="manual")
        await run.stage_report(session, search, [reported("Wingtip", "Programs Lead")], done=False)
        await session.commit()
        return search.id


@pytest.mark.parametrize("error", [Busy("the turn did not come"), OperationalError("update", {}, Exception("locked"))])
async def test_the_apps_own_trouble_finishing_a_search_leaves_it_open_for_the_next_look(js, monkeypatch, error):
    search_id = await _open_search()

    async def complete(self, *a, **k):
        raise error

    monkeypatch.setattr(type(process.engine()), "complete", complete)
    async with db.session_factory()() as session:
        search = await session.get(SearchRun, search_id)
        with pytest.raises(type(error)):
            await run.finish_round(session, search)
        await session.rollback()
    async with db.session_factory()() as session:
        assert (await session.get(SearchRun, search_id)).status == "open", "nothing was closed or lost"


async def test_a_process_that_fails_still_closes_the_search_as_failed(js, monkeypatch):
    search_id = await _open_search()

    async def complete(self, *a, **k):
        raise RuntimeError("the step broke")

    monkeypatch.setattr(type(process.engine()), "complete", complete)
    async with db.session_factory()() as session:
        search = await session.get(SearchRun, search_id)
        with pytest.raises(run.RoundFailed):
            await run.finish_round(session, search)
        await session.commit()
    async with db.session_factory()() as session:
        assert (await session.get(SearchRun, search_id)).status == "failed"


async def test_a_search_another_writer_finished_as_the_report_was_saved_is_not_ended_again(js, monkeypatch):
    """The report saves what it staged and lets the writer's turn go before it finishes the search, so the finish time
    can wind the same search down there (`wind_down`). The report then tells what is stored: it completes nothing a
    second time and marks nothing failed."""
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        search_id = (await run.start_round(session, OWNER)).id
        await session.commit()
    real = db.release_if_free
    others: list[str] = []

    async def release_then_the_finish_time_comes(session):
        released = await real(session)
        if not others:
            others.append("at work")  # its own finish lets go too, and is not another finish time
            async with db.session_factory()() as other:
                others[0] = await run.wind_down(other, await other.get(SearchRun, search_id), "finish",
                                                "the finish time")
                await other.commit()
        return released

    monkeypatch.setattr(db, "release_if_free", release_then_the_finish_time_comes)
    async with db.session_factory()() as session:
        search = await session.get(SearchRun, search_id)
        reply = await run.stage_report(session, search, [reported("Fabrikam", "Head of Delivery")], done=True)
        await session.commit()
    assert others == ["kept"], "the other writer finished the search"
    async with db.session_factory()() as session:
        row = await session.get(SearchRun, search_id)
        assert row.status == "done", "the search the other writer finished is not marked failed"
        assert (reply["staged"], reply["done"]) == (1, True)
        assert (reply["summary"], reply["counts"]) == (row.summary, row.counts)
        assert row.counts["stopped"] == "finish" and "Stopped: the finish time" in row.summary
