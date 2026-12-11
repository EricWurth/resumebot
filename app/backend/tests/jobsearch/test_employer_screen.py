"""The employer screen (the owner, 2026-11-25: "USUALLY on a job board the company name is shown alongside the title.
Can we filter on that? No reason to grab a posting from [a job board] for a company we already read their job board";
"yes build it"; PRD 30.1 step 3b): a job board's posting of an employer whose own board the night reads is stored,
stopped with its reason, its page is not opened, no role is made of it and no browser item is queued for it. Made-up
employers only. The words the screen says are written out here on purpose: they are what the owner reads."""

import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import func, select

from app import db
from app.jobsearch import ats
from app.jobsearch.employers import core as employers
from app.jobsearch.fetch import host_stops
from app.jobsearch.gating import employer_screen, regate, sift
from app.jobsearch.missions import boards_night
from app.jobsearch.models import BrowserItem, JobPosting, Opportunity
from app.jobsearch.profile import store as profile_store
from app.sites import job_systems, where
from app.sites.models import AUTO, BY_APP, Site
from tests.support import EXAMPLE_SYSTEM, OWNER, load_profile

NOW = datetime(2026, 11, 25, 5, 30, tzinfo=UTC)
REASON = "its employer's own board is read"
LINE = "employer_board"
BOARD = uuid.uuid4()  # a job board's source: no employer's id


async def _read_employer(session, name="Northwind Cooperative", aliases=("Northwind Co-op",), owner=OWNER, **changes):
    """An employer whose own board the night reads: its site on, read by the app, on a system with a reader."""
    await load_profile(session, owner)
    employer = await employers.find_or_make(session, owner, name)
    employer.aliases = list(aliases)
    employer.careers_url, employer.check_directly = "https://northwind.example.test/jobs", True
    employer.ats, employer.board = EXAMPLE_SYSTEM, {"slug": "northwind"}
    for key, value in changes.items():
        setattr(employer, key, value)
    await session.flush()
    await where.seed_employer_sites(session, owner)
    site = (await session.scalars(select(Site).where(Site.employer_id == employer.id))).one()
    site.read_by, site.read_found = AUTO, BY_APP
    await session.flush()
    return employer, site


def _card(company, ext_id="1", system=ats.JOB_SITE, source=BOARD, **more):
    return JobPosting(owner=OWNER, employer_id=source, ats=system, ext_id=ext_id, company=company,
                      title="Programs Director", first_seen=NOW, last_seen=NOW, links=[], location="Remote",
                      work_mode="remote", **more)


async def _sift(session, *rows):
    session.add_all(rows)
    await session.flush()
    return await sift.sift(session, OWNER, await profile_store.current(session, OWNER), now=NOW)


async def test_a_job_boards_posting_of_an_employer_whose_board_is_read_is_stored_stopped_with_its_reason(js):
    async with db.session_factory()() as session:
        await _read_employer(session)
        result = await _sift(session, _card("Northwind Cooperative", "1"), _card("Northwind Co-op", "2"),
                             _card("Someone Else", "3"))
        assert [c["posting"].ext_id for c in result["candidates"]] == ["3"], (result["stopped"], "by name and by alias")
        assert result["stopped"] == {REASON: 2}, "the night's one count of them"
        rows = {p.ext_id: p for p in (await session.scalars(select(JobPosting))).all()}
        assert rows["1"].filtered_by == REASON and rows["1"].stop_gate_id == LINE and rows["1"].route is None
        assert rows["2"].filtered_by == REASON and rows["3"].filtered_by is None, "kept, with its reason"
        assert await session.scalar(select(func.count()).select_from(Opportunity)) == 0, "no role is made of it"


async def test_a_posting_read_in_the_owners_browser_is_screened_the_same(js):
    async with db.session_factory()() as session:
        await _read_employer(session)
        result = await _sift(session, _card("Northwind Cooperative", "1", system=ats.BROWSER))
        assert result["candidates"] == [] and result["stopped"] == {REASON: 1}


async def test_the_employers_own_board_and_a_role_or_a_read_anyway_posting_are_never_screened(js):
    async with db.session_factory()() as session:
        employer, _ = await _read_employer(session)
        result = await _sift(
            session,
            _card("Northwind Cooperative", "1", system=EXAMPLE_SYSTEM, source=employer.id),  # its own board
            _card("Northwind Cooperative", "2", system=ats.OWN_SITE, source=employer.id),  # its own site's skill
            _card("Northwind Cooperative", "3", system=ats.OWNER),  # a job the owner added by its link
            _card("Northwind Cooperative", "4", owner_override=True))  # read anyway
        assert result["stopped"] == {}
        assert sorted(c["posting"].ext_id for c in result["candidates"]) == ["1", "2", "3", "4"]


@pytest.mark.parametrize("how", ["site off", "gated", "not watched", "job system off", "host stopped", "host resting"])
async def test_an_employer_whose_board_is_not_read_tonight_does_not_screen(js, how):
    async with db.session_factory()() as session:
        employer, site = await _read_employer(session)
        if how == "site off":
            site.on = False
        elif how == "gated":
            employer.gated, employer.gated_reason = True, "never"
        elif how == "not watched":
            employer.check_directly = False
            site.read_by, site.read_found = "browser", "browser"
        elif how == "job system off":
            await job_systems.switch(session, OWNER, EXAMPLE_SYSTEM, False)
        else:
            await host_stops.load(session, OWNER, NOW)
            await host_stops.stop(session, OWNER, "northwind.example.test", NOW, "refused",
                                  rest=how == "host resting")
        await session.flush()
        result = await _sift(session, _card("Northwind Cooperative", "1"))
        host_stops.reset()
        if how == "gated":  # the owner's own gate on the employer stops it, with its own reason
            assert result["stopped"] != {REASON: 1}
        else:
            assert result["stopped"] == {} and [c["posting"].ext_id for c in result["candidates"]] == ["1"]


async def test_a_re_gate_leaves_a_screened_posting_as_it_is(js):
    async with db.session_factory()() as session:
        await _read_employer(session)
        await _sift(session, _card("Northwind Cooperative", "1"))
        await regate.run(session, OWNER, cause="test")
        row = (await session.scalars(select(JobPosting))).one()
        assert row.filtered_by == REASON and row.stop_gate_id == LINE
        assert await regate.stale(session, OWNER) == 0


@pytest.mark.parametrize("how", ["site off", "job system off", "host stopped"])
async def test_a_re_gate_releases_a_screened_posting_whose_employers_board_is_no_longer_read(js, how):
    """The screen is judged again each night (the module's own words): a stop made while the board was read does not
    follow the board when it fails, is stopped or is switched off, or the role is lost on both paths."""
    async with db.session_factory()() as session:
        _employer, site = await _read_employer(session)
        await _sift(session, _card("Northwind Cooperative", "1"))
        if how == "site off":
            site.on = False
        elif how == "job system off":
            await job_systems.switch(session, OWNER, EXAMPLE_SYSTEM, False)
        else:
            await host_stops.load(session, OWNER, datetime.now(UTC))
            await host_stops.stop(session, OWNER, "northwind.example.test", datetime.now(UTC), "refused")
        await session.flush()
        report = await regate.run(session, OWNER, cause="test")
        host_stops.reset()
        row = (await session.scalars(select(JobPosting))).one()
        assert row.filtered_by is None and row.stop_gate_id is None and row.route == "roles", how
        assert report.postings_released == 1


async def test_a_re_gate_keeps_a_screened_posting_whose_employers_board_is_still_read(js):
    async with db.session_factory()() as session:
        await _read_employer(session)
        await _sift(session, _card("Northwind Cooperative", "1"))
        report = await regate.run(session, OWNER, cause="test")
        row = (await session.scalars(select(JobPosting))).one()
        assert row.filtered_by == REASON and row.stop_gate_id == LINE and report.postings_released == 0


async def test_no_browser_item_is_queued_for_a_screened_posting(js):
    from app.jobsearch.browser import queue as bq

    async with db.session_factory()() as session:
        await _read_employer(session)
        await _sift(session, _card("Northwind Cooperative", "1"))
        await bq.refresh(session, OWNER, NOW)
        assert await session.scalar(select(func.count()).select_from(BrowserItem)) == 0


async def test_a_sites_detail_request_is_not_asked_for_a_job_boards_posting_of_a_read_employer(js, monkeypatch):
    from types import SimpleNamespace

    from app.jobsearch.browser.recipes import live as recipe_live
    from app.jobsearch.fetch import polite
    from app.sites import skills

    asked: list[str] = []

    async def read_detail(_fetch, _recipe, ext_id):
        asked.append(ext_id)
        return SimpleNamespace(text=f"text of {ext_id}")

    monkeypatch.setattr(skills, "parse_recipe", lambda _r: skills.RequestRecipe.model_construct(detail=object()))
    monkeypatch.setattr(skills, "read_detail", read_detail)
    listing = SimpleNamespace(postings=[{"ext_id": "a", "title": "Programs Director", "company": "Northwind Co-op"},
                                        {"ext_id": "b", "title": "Programs Director", "company": "Someone Else"}])
    async with db.session_factory()() as session:
        await _read_employer(session)
        read = await employer_screen.read_employers(session, OWNER)
        row = SimpleNamespace(owner=OWNER, recipe={})
        assert await recipe_live.with_details(session, polite.Fetcher(), row, listing, None, 10, frozenset(), read) == 1
    assert asked == ["b"]


def test_the_nights_report_counts_what_the_screen_stopped():
    words = boards_night.summary_words({"employers": 1, "new": 3}, {"candidates": 1, "stopped": {REASON: 2}})
    assert f"2 {REASON}" in words.splitlines()
