"""A first refusal pauses a board for a day; it does not retire its skill (docs/PRD.md 29.4; the owner, 2026-11-19:
"make it two refusals. one site doing maintenence or being down doesn't mean its broken forever. If it fails - we
just need to make a new runbook"). A refusal retires a skill only when it left the board stopped for good; a
changed shape still retires it at once. Every site is made up; no network."""

from datetime import timedelta

from sqlalchemy import select

from app import db
from app.jobsearch.employers import core as employers
from app.jobsearch.fetch import host_stops
from app.sites import skills, where
from app.sites.models import Site
from app.timeutil import utc_now
from tests.support import EXAMPLE_SYSTEM, OWNER


async def _watched(session, name):
    employer = await employers.find_or_make(session, OWNER, name)
    employer.careers_url = f"https://{name.lower()}.example.test/jobs"
    employer.ats, employer.board, employer.check_directly = EXAMPLE_SYSTEM, {"slug": name.lower()}, True
    await session.flush()
    await where.seed_employer_sites(session, OWNER)
    site = (await session.scalars(select(Site).where(Site.employer_id == employer.id))).one()
    return employer, site


def _fault(employer, kind):
    return {"employer_id": str(employer.id), "employer": employer.name, "kind": kind, "why": kind}


async def _refuse(session, site, times):
    """Record `times` refusals of the site's host the way the fetcher does: the first pauses, the next (after the pause)
    stops for good."""
    host = host_stops.key_of(site.url.split("/")[2])
    now = utc_now()
    for n in range(times):
        await host_stops.stop(session, OWNER, host, now - timedelta(days=2 * (times - n - 1)), "refused (403)")
    await session.flush()


async def test_a_board_refused_once_is_paused_and_keeps_its_skill(js):
    async with db.session_factory()() as session:
        employer, site = await _watched(session, "Echo")
        await _refuse(session, site, 1)
        retired = await where.retire_broken(session, OWNER, [_fault(employer, "refused")])
        assert retired == []
        assert (await skills.current_skill(session, site.id)).version == 1, "a pause, not a retirement"
        assert employer.id not in await where.unreadable_employer_ids(session, OWNER), "read after the pause"


async def test_a_board_refused_with_no_stop_recorded_keeps_its_skill(js):
    async with db.session_factory()() as session:
        employer, site = await _watched(session, "Echo")
        assert await where.retire_broken(session, OWNER, [_fault(employer, "refused")]) == []
        assert (await skills.current_skill(session, site.id)).version == 1


async def test_a_board_refused_a_second_time_is_stopped_for_good_and_loses_its_skill(js):
    async with db.session_factory()() as session:
        employer, site = await _watched(session, "Echo")
        await _refuse(session, site, 2)
        assert await where.retire_broken(session, OWNER, [_fault(employer, "refused")]) == ["Echo"]
        assert await skills.current_skill(session, site.id) is None
        assert employer.id in await where.unreadable_employer_ids(session, OWNER)


async def test_a_changed_shape_still_retires_the_skill(js):
    async with db.session_factory()() as session:
        employer, site = await _watched(session, "Echo")
        assert await where.retire_broken(session, OWNER, [_fault(employer, "shape")]) == ["Echo"]
        assert await skills.current_skill(session, site.id) is None
