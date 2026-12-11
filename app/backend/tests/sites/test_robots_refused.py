"""A job system whose own read route robots.txt refuses (the owner, 2026-11-19): it is not shown or used as readable,
the Where to look row says what really happened, and its boards go to the employer's own page. Every employer, host and
address is made up; no network."""

from datetime import timedelta
from urllib.parse import urlsplit

import pytest
from sqlalchemy import select

from app import db
from app.jobsearch import adapters, ats
from app.jobsearch.fetch import polite
from app.jobsearch.fetch.polite import RobotsRefused
from app.jobsearch.models import JobPosting
from app.jobsearch.postings import index as postings
from app.jobsearch.postings import site_reads
from app.sites import feed_read, job_systems, registry, robots_refused, skills, where
from app.sites.models import Site
from app.timeutil import utc_now
from tests.sites.builders import SYSTEM_A, board_of
from tests.sites.test_job_systems import _employer, _posting, _world
from tests.support import OWNER, load_profile


def _read_host(system: str) -> str:
    """A host the system's list is read at, made from its runbook's read address."""
    runbook = next(r for r in registry.current().runbooks if r.key == system)
    read = feed_read.of(runbook)
    assert read is not None
    return (urlsplit(read.url).hostname or "").replace("{slug}", "acme").replace("{host}", "acme.example.test")


def _refusal(system: str = SYSTEM_A) -> str:
    return f"robots.txt on {_read_host(system)} asks not to read /api/v1/boards/acme"


def _row(rows: list[dict]) -> dict:
    return next(r for r in rows if r["key"] == SYSTEM_A)


def test_a_plain_feed_whose_runbook_says_its_read_route_is_refused_has_no_list_reader_and_is_read_in_the_browser():
    flagged = robots_refused.flagged()
    assert flagged, "an install holds a plain feed whose list route robots.txt disallows"
    for key in flagged:
        assert key not in adapters.ADAPTERS and key in adapters.POSTING_ONLY, key
        assert ats.SYSTEMS[key].how == "hard", key


def test_the_note_of_a_refused_read_names_its_host_and_no_other_note_does():
    assert robots_refused.host_of("robots.txt on api.example.test asks not to read /v1/x") == "api.example.test"
    assert robots_refused.host_of("example.test refused the request (403)") is None
    assert robots_refused.host_of(None) is None


async def test_a_refused_read_route_is_kept_on_its_host_and_holds_for_a_month(js):
    async with db.session_factory()() as session:
        assert await robots_refused.record(session, OWNER, "example.test answered 403", utc_now()) is None
        assert await robots_refused.systems(session, OWNER) == set()
        host = await robots_refused.record(session, OWNER, _refusal(), utc_now())
        assert host == _read_host(SYSTEM_A)
        assert await robots_refused.systems(session, OWNER) == {SYSTEM_A}
        later = utc_now() + robots_refused.HOLDS + timedelta(days=1)
        assert await robots_refused.systems(session, OWNER, later) == set(), "tried again once after the month"


async def test_a_refusal_of_a_board_read_is_recorded_by_the_nights_read(js, monkeypatch):
    class Refusing:
        key, filters = SYSTEM_A, False

        async def read(self, _fetch, _board):
            raise RobotsRefused(_refusal())

    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        employer = await _employer(session, "Acme", system=SYSTEM_A, board=board_of("acme"))
        monkeypatch.setattr(adapters, "ADAPTERS", {SYSTEM_A: Refusing()})
        fetch = polite.make()
        try:
            result = await postings.refresh(session, OWNER, fetch, only=[employer])
        finally:
            await fetch.close()
        assert result["failed"] == 1
        assert await robots_refused.systems(session, OWNER) == {SYSTEM_A}


async def test_a_refused_system_says_so_has_no_switch_and_lists_the_boards_never_read(js):
    async with db.session_factory()() as session:
        await _world(session)
        await robots_refused.record(session, OWNER, _refusal(), utc_now())
        row = _row(await job_systems.listing(session, OWNER))
        assert (row["can_read"], row["on"]) == (False, False)
        assert row["status"] == f"Not read: {robots_refused.WHY}"
        assert {e["name"] for e in row["employer_names"]} == {"Acme"}, "the watched board, never read"
        with pytest.raises(where.WhereError, match="no switch"):
            await job_systems.switch(session, OWNER, SYSTEM_A, True)


async def test_a_system_says_read_nightly_only_once_a_board_was_read_through_it(js):
    async with db.session_factory()() as session:
        world = await _world(session)
        assert _row(await job_systems.listing(session, OWNER))["status"] == job_systems.NOT_READ_YET
        world["acme"].fetch_ok, world["acme"].fetch_kind = False, "refused"
        await session.flush()
        assert _row(await job_systems.listing(session, OWNER))["status"] == job_systems.BOARDS_REFUSED
        world["borealis"].fetch_ok = True
        await session.flush()
        status = _row(await job_systems.listing(session, OWNER))["status"]
        assert status.startswith("Read ") and status != job_systems.NOT_READ_YET


async def test_a_refused_system_is_given_no_new_boards(js):
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        await robots_refused.record(session, OWNER, _refusal(), utc_now())
        employer = await _employer(session, "Acme", system=SYSTEM_A, board=board_of("acme"), watched=True)
        assert where._adapter_recipe(employer, {SYSTEM_A}) is None
        assert where._adapter_recipe(employer) is not None
        await where.seed_employer_sites(session, OWNER)
        site = (await session.scalars(select(Site).where(Site.employer_id == employer.id))).one()
        assert await skills.current_skill(session, site.id) is None, "no reader of the refused system was assigned"


async def test_the_nights_read_leaves_a_refused_system_to_the_employers_own_page(js):
    async with db.session_factory()() as session:
        await _world(session)
        site = (await session.scalars(select(Site).where(Site.label == "Acme"))).one()
        held = await skills.current_skill(session, site.id)
        assert held is not None and held.recipe["kind"] == "adapter"
        await robots_refused.record(session, OWNER, _refusal(), utc_now())
        built_in, _ = await site_reads.plan(session, OWNER, await where.watched_employers(session, OWNER))
        assert {e.name for e in built_in}.isdisjoint({"Acme", "Borealis"}), "no board of it is read"
        assert await skills.current_skill(session, site.id) is None, "its reader is retired: its own page is learned"


async def test_the_roles_a_system_brought_are_the_open_postings_of_its_listed_boards(js):
    """Old: any role whose link was on the system's host counted for it, closed postings too. New: only the roles of
    the open postings its boards read."""
    async with db.session_factory()() as session:
        world = await _world(session)
        await _posting(session, world["acme"], "1", became_a_role=True)
        await _posting(session, world["acme"], "2", became_a_role=True)
        posting = (await session.scalars(select(JobPosting).where(JobPosting.ext_id == "2"))).one()
        posting.closed_at = utc_now()
        await session.flush()
        assert _row(await job_systems.listing(session, OWNER))["roles"] == 1
