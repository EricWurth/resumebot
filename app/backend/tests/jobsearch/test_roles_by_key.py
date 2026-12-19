"""The callers that ask whether a writing is a role the owner has (the mail's `the_role`, the analyst's `name_added`, a
search's `dedupe`, the role-making step) look the role up by the keys of that writing (`same_role.known_roles_for`) and
keep no index of every role the owner has (the owner's 2026-12-10 ruling: no kept index, a keyed build). Every name is
made up."""

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import select, update

from app import db
from app.jobsearch import actions
from app.jobsearch.imports import tracker
from app.jobsearch.mail import create as mail_create
from app.jobsearch.measures.pay_place import match_key
from app.jobsearch.missions import search_run as run
from app.jobsearch.models import ADDED_LINK, ORIGIN_OWNER, JobPosting, Opportunity, SearchRun
from app.jobsearch.pipeline import from_posting as role_from_posting
from app.jobsearch.research import analysis
from tests.employer_builders import make_employer, make_role
from tests.support import EXAMPLE_SYSTEM, OWNER, load_profile, reported, tracker_row, tracker_workbook


async def test_the_role_a_mail_names_is_found_under_any_name_its_employer_goes_by(js):
    async with db.session_factory()() as session:
        harbor = await make_employer(session, "Harbor Mutual Insurance", aliases=["Harbor Insurance"])
        role = make_role(harbor, "Director, Programs", company="Harbor Mutual")
        other = make_role(await make_employer(session, "Harbor Health"), "Director, Programs")
        session.add_all([role, other])
        await session.commit()
        role_id = role.id
    async with db.session_factory()() as session:
        assert await mail_create.the_role(session, OWNER, "Harbor Insurance", "Director — Programs") == role_id
        the_role = mail_create.the_role
        assert await the_role(session, OWNER, "Harbor Mutual Insurance, Inc.", "Director, Programs") == role_id
        assert await the_role(session, OWNER, "Harbor Mutual Insurance", "Senior Director, Programs") is None


async def test_a_search_sets_aside_a_role_the_owner_has_in_another_writing_without_the_whole_index(js):
    title = "Director — Programs"
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        await tracker.import_tracker(session, OWNER, tracker_workbook([
            tracker_row("Northwind Bank", "Director, Programs", status="applied")]))
        started = await run.start_round(session, OWNER, started_by="manual")
        await session.commit()
    async with db.session_factory()() as session:
        staged = await session.get(SearchRun, started.id)
        await run.stage_report(session, staged, [reported("Northwind Bank", title),
                                                 reported("Contoso", "Head of Delivery")], done=False)
        data = {"owner": OWNER, "run": str(staged.id)}
        taken = await actions.take_reported(session, None, data)
        kept = await actions.dedupe(session, None, {**data, "taken": taken})
        assert [role["key"] for role in kept["roles"]] == ["contoso|head of delivery"] and kept["duplicates"] == 1


async def test_a_job_added_by_its_link_is_named_from_the_posting_unless_the_owner_has_that_role_under_another_name(js):
    link = "https://jobs.example.test/jobs/view/3912345678"
    async with db.session_factory()() as session:
        harbor = await make_employer(session, "Harbor Mutual Insurance", aliases=["Harbor Insurance"])
        held = make_role(harbor, "Director, Programs", company="Harbor Mutual")
        added = [Opportunity(owner=OWNER, slug=f"added-{n}", company=ADDED_LINK, title=link + str(n), url=link + str(n),
                             match_key=f"added link|{link}{n}", origin=ORIGIN_OWNER, fit=0) for n in (1, 2)]
        session.add_all([held, *added])
        await session.commit()
        held_id, first, second = held.id, added[0].id, added[1].id
    async with db.session_factory()() as session:
        same = SimpleNamespace(company="Harbor Insurance", title="Director - Programs")
        assert await analysis.name_added(session, OWNER, await session.get(Opportunity, first), same) is False
        new = SimpleNamespace(company="Harbor Insurance", title="Chief of Staff")
        assert await analysis.name_added(session, OWNER, await session.get(Opportunity, second), new) is True
        assert (await session.get(Opportunity, first)).company == ADDED_LINK, "it keeps the link as its name"
        assert (await session.get(Opportunity, second)).title == "Chief of Staff"
        assert held_id != first


# --- making roles from postings: the batch's roles are looked up by the postings' own keys ---------------------------

NOW = datetime(2026, 12, 12, 5, 0, tzinfo=UTC)


def _posting(n: int, company: str, title: str, **more) -> JobPosting:
    return JobPosting(
        owner=OWNER, employer_id=uuid.uuid4(), ats=EXAMPLE_SYSTEM, ext_id=f"p{n}", company=company, title=title,
        match_key=match_key(company, title), location="Remote", work_mode="remote", url=f"https://jobs.example.test/{n}",
        first_seen=NOW - timedelta(minutes=n), last_seen=NOW, filtered_at=NOW, route="roles", links=[], **more)


async def test_two_postings_of_one_role_in_two_writings_make_one_role_and_a_known_role_is_not_made_again(js):
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        harbor = await make_employer(session, "Harbor Mutual Insurance", aliases=["Harbor Insurance"])
        held = make_role(harbor, "Director, Programs", company="Harbor Mutual")
        session.add_all([held, _posting(1, "Fabrikam", "Programs Lead"), _posting(2, "Fabrikam", "Programs - Lead"),
                         _posting(3, "Harbor Insurance", "Director — Programs")])
        await session.flush()
        held_id = held.id
        assert await role_from_posting.make_roles(session, OWNER) == 1
        roles = (await session.scalars(select(Opportunity).where(Opportunity.company == "Fabrikam"))).all()
        assert len(roles) == 1
        postings = {p.ext_id: p.opportunity_id for p in (await session.scalars(select(JobPosting))).all()}
        assert postings["p1"] == postings["p2"] == roles[0].id
        assert postings["p3"] == held_id, "a role the owner has under the employer's other name is not made again"


def _rename_p2_after_the_first_slice(monkeypatch, company: str, title: str) -> None:
    """One posting a slice, and the second posting is changed to this writing once the first slice is made."""
    monkeypatch.setattr(role_from_posting, "SLICE", 1)
    real = role_from_posting._make_slice
    calls: list[int] = []

    async def slice_then_rename(session, owner, rows, **kept):
        made = await real(session, owner, rows, **kept)
        calls.append(made)
        if len(calls) == 1:
            await session.execute(update(JobPosting).where(JobPosting.ext_id == "p2").values(
                company=company, title=title, match_key=match_key(company, title)))
        return made

    monkeypatch.setattr(role_from_posting, "_make_slice", slice_then_rename)


async def _make_roles(session, inside_a_savepoint: bool) -> int:
    if not inside_a_savepoint:
        return await role_from_posting.make_roles(session, OWNER)
    async with session.begin_nested():
        return await role_from_posting.make_roles(session, OWNER)


@pytest.mark.parametrize("inside_a_savepoint", [False, True])
async def test_a_posting_written_another_way_since_the_ids_were_read_is_still_the_role_made_before_it(
        js, monkeypatch, inside_a_savepoint):
    """Two slices. Between them a posting of the second is changed to another writing of the role the first made."""
    _rename_p2_after_the_first_slice(monkeypatch, "Fabrikam", "Programs - Lead")
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        session.add_all([_posting(1, "Fabrikam", "Programs Lead"), _posting(2, "Contoso", "Unrelated Job")])
        await session.commit()
    async with db.session_factory()() as session:
        assert await _make_roles(session, inside_a_savepoint) == 1
        postings = {p.ext_id: p.opportunity_id for p in (await session.scalars(select(JobPosting))).all()}
        assert len((await session.scalars(select(Opportunity))).all()) == 1
        assert postings["p1"] is not None and postings["p1"] == postings["p2"]


@pytest.mark.parametrize("inside_a_savepoint", [False, True])
async def test_a_posting_changed_since_the_ids_were_read_to_a_role_the_owner_already_had_is_not_made_again(
        js, monkeypatch, inside_a_savepoint):
    """The role is one neither the batch made nor the first look read (no posting was written like it then): only asking
    again for the changed writing finds it."""
    _rename_p2_after_the_first_slice(monkeypatch, "Harbor Insurance", "Director - Programs")
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        harbor = await make_employer(session, "Harbor Mutual Insurance", aliases=["Harbor Insurance"])
        held = make_role(harbor, "Director, Programs", company="Harbor Mutual")
        session.add_all([held, _posting(1, "Fabrikam", "Programs Lead"), _posting(2, "Contoso", "Unrelated Job")])
        await session.commit()
        held_id = held.id
    async with db.session_factory()() as session:
        assert await _make_roles(session, inside_a_savepoint) == 1, "the first posting's role alone"
        postings = {p.ext_id: p.opportunity_id for p in (await session.scalars(select(JobPosting))).all()}
        assert postings["p2"] == held_id
        assert len((await session.scalars(select(Opportunity))).all()) == 2
