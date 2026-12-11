"""A housekeeping part that looks on a reader and finds something owed still does what it did (`housekeeping.settle`).

`test_idle_passes_take_no_turn.py` holds the empty world: no part begins, no turn. Here each part that has a look
(`checks` in `settle`) is given one row it owes work on, and the work is done: the look is the part's own condition, so
a part never skips what it would have done. Every name is made up and no test reaches the network."""

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from app import db
from app.jobsearch.models import BrowserItem, HandOut, ParseJob, RoleTagJob, SearchRun
from app.jobsearch.work import housekeeping
from tests.builders import parse_job
from tests.support import OWNER


async def _settle(*parts: str) -> dict[str, int]:
    async with db.session_factory()() as session:
        did = await housekeeping.settle(session, OWNER, parts)
        await session.commit()
    return did


async def test_a_late_job_is_failed_by_the_late_part(js):
    late = await parse_job(age=timedelta(hours=2))
    await _settle("jobs_late")
    async with db.session_factory()() as session:
        assert (await session.get(ParseJob, uuid.UUID(late))).state == "failed"


async def test_an_old_job_row_is_dropped_by_the_old_part(js):
    old = await parse_job("done", age=timedelta(days=3))
    await _settle("jobs_old")
    async with db.session_factory()() as session:
        assert await session.get(ParseJob, uuid.UUID(old)) is None


async def test_a_lapsed_claim_is_removed_by_the_claims_part(js):
    now = datetime.now(UTC)
    async with db.session_factory()() as session:
        session.add(HandOut(owner=OWNER, kind="parser", items=[], lease_until=now - timedelta(hours=3),
                            created_at=now - timedelta(hours=3)))
        await session.commit()
    assert (await _settle("claims"))["claims"] == 1
    async with db.session_factory()() as session:
        assert (await session.scalars(select(HandOut.id).where(HandOut.owner == OWNER))).all() == []


async def test_a_lease_that_ran_out_is_given_back_by_the_leases_part(js):
    now = datetime.now(UTC)
    item = BrowserItem(id=uuid.uuid4(), owner=OWNER, kind="listing", target="page", link="https://jobs.example.test/1",
                       domain="jobs.example.test", state="leased", leased_by="session-9", tries=0, next_at=now,
                       lease_until=now - timedelta(minutes=5), priority=1, order_at=now, code_at=None,
                       code_only=False, created_at=now - timedelta(hours=1))
    async with db.session_factory()() as session:
        session.add(item)
        await session.commit()
    assert (await _settle("leases"))["leases"] == 1
    async with db.session_factory()() as session:
        assert (await session.get(BrowserItem, item.id)).state == "waiting"


async def test_an_open_tagging_job_with_no_role_left_is_closed_by_the_tagging_part(js):
    async with db.session_factory()() as session:
        job = RoleTagJob(owner=OWNER, status="open", counts={"total": 1})
        session.add(job)
        await session.commit()
    await _settle("tagging")
    async with db.session_factory()() as session:
        assert (await session.get(RoleTagJob, job.id)).status == "done"


async def test_a_search_nothing_called_about_is_taken_up_again_by_the_search_part(js):
    async with db.session_factory()() as session:
        run = SearchRun(owner=OWNER, status="open", started_at=datetime.now(UTC) - timedelta(days=2),
                        session_id="gone")
        session.add(run)
        await session.commit()
    assert (await _settle("search_steps"))["search_steps"] == 1
    async with db.session_factory()() as session:
        assert (await session.get(SearchRun, run.id)).session_id is None
