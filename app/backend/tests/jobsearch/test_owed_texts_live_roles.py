"""The postings owed a description read are those of live roles (docs/PRD.md 39.6; the owner, 2026-12-09: "yes, go
ahead"): a posting a filter stopped, or whose role is already closed, is owed none. Everything is made up."""

import pytest
from sqlalchemy import select

from app import db
from app.jobsearch import stages
from app.jobsearch.models import JobPosting, Opportunity
from tests.jobsearch.test_descriptions import _acme, _post, _the_set
from tests.jobsearch.text_layers import enter_texts
from tests.support import OWNER


async def _role(session, slug: str, status: str) -> Opportunity:
    role = Opportunity(owner=OWNER, slug=slug, company="Acme", title=slug, match_key=f"acme|{slug}", status=status)
    session.add(role)
    await session.flush()
    return role


async def test_a_posting_whose_role_is_gated_out_is_not_owed(js):
    async with db.session_factory()() as session:
        acme = await _acme(session)
        role = await _role(session, "gated", stages.GATED_OUT)
        session.add(_post(acme.id, "gated", route=None, opportunity_id=role.id))
        await enter_texts(session)
        assert await _the_set(session) == set()


@pytest.mark.parametrize("status", [stages.GONE_QUIET, stages.WITHDREW, stages.REJECTED])
async def test_a_posting_whose_role_has_ended_is_not_owed(js, status):
    async with db.session_factory()() as session:
        acme = await _acme(session)
        role = await _role(session, "ended", status)
        session.add(_post(acme.id, "ended", route=None, opportunity_id=role.id))
        await enter_texts(session)
        assert await _the_set(session) == set()


async def test_a_posting_the_title_screen_stopped_with_no_role_is_not_owed(js):
    async with db.session_factory()() as session:
        acme = await _acme(session)
        session.add(_post(acme.id, "screened", filtered_by="not your kind of job: sales", judged_by="titles",
                          route=None))
        await enter_texts(session)
        assert await _the_set(session) == set()


async def test_a_posting_of_a_live_role_and_one_with_no_role_and_no_stop_are_owed(js):
    async with db.session_factory()() as session:
        acme = await _acme(session)
        role = await _role(session, "live", stages.FOLLOWUP_NEEDED)
        session.add_all([_post(acme.id, "live", route=None, opportunity_id=role.id), _post(acme.id, "none")])
        await enter_texts(session)
        assert await _the_set(session) == {"live", "none"}


async def test_a_job_the_owner_added_or_read_anyway_is_still_owed_and_a_regated_role_brings_its_posting_back(js):
    async with db.session_factory()() as session:
        acme = await _acme(session)
        role = await _role(session, "back", stages.GATED_OUT)
        session.add_all([
            _post(acme.id, "added", owner_override=True, route="reader"),
            _post(acme.id, "anyway", owner_override=True, filtered_by="not your kind of job: sales",
                  judged_by="titles", route=None),
            _post(acme.id, "back", route=None, opportunity_id=role.id)])
        await enter_texts(session)
        assert await _the_set(session) == {"added", "anyway"}
        role.status = stages.FIRST_IMPRESSION  # leaves Gated out: owed again by the query alone
        await session.flush()
        assert await _the_set(session) == {"added", "anyway", "back"}
        assert (await session.scalars(select(JobPosting).where(JobPosting.ext_id == "back"))).one()
