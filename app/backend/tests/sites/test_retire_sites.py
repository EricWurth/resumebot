"""A site the app made for an employer follows the employer's board (docs/PRD.md 32.3, 2.54.4): switched off, kept with
its reason, when the board is cleared or forgotten; moved when the board changes; never touched when the owner added
it. Every name is made up and no test reaches the network."""

from sqlalchemy import select

from app import db
from app.jobsearch.employers import core as employers
from app.sites import where
from app.sites.models import Site
from tests.sites.builders import SYSTEM_A, board_link, board_of
from tests.support import OWNER


async def _seeded(session, name="Acme", slug="acme"):
    employer = await employers.find_or_make(session, OWNER, name)
    employer.ats, employer.board = SYSTEM_A, board_of(slug)
    employer.board_url, employer.check_directly = board_link(SYSTEM_A, slug), True
    await session.flush()
    await where.seed_employer_sites(session, OWNER)
    site = await session.scalar(select(Site).where(Site.owner == OWNER, Site.employer_id == employer.id))
    assert site is not None and site.on
    return employer, site


async def test_a_site_is_switched_off_and_kept_when_its_employers_board_is_cleared(js):
    async with db.session_factory()() as session:
        employer, site = await _seeded(session)
        employer.ats, employer.board, employer.board_url, employer.careers_url = None, {}, None, None
        await session.flush()
        await where.seed_employer_sites(session, OWNER)
        await session.refresh(site)
        assert (site.on, site.off_by, site.off_note) == (False, "app", where.RETIRED_NOTE)
        assert site.employer_id == employer.id, "the row is kept"


async def test_a_retired_site_comes_back_when_the_employer_has_an_address_again(js):
    async with db.session_factory()() as session:
        employer, site = await _seeded(session)
        old = site.url
        employer.ats, employer.board, employer.board_url, employer.careers_url = None, {}, None, None
        await session.flush()
        await where.seed_employer_sites(session, OWNER)
        employer.ats, employer.board, employer.board_url = SYSTEM_A, board_of("acme2"), board_link(SYSTEM_A, "acme2")
        await session.flush()
        await where.seed_employer_sites(session, OWNER)
        await session.refresh(site)
        assert site.url == board_link(SYSTEM_A, "acme2") != old
        assert (site.on, site.off_note) == (True, None)


async def test_a_site_moves_to_the_employers_new_board_when_the_board_changes(js):
    async with db.session_factory()() as session:
        employer, site = await _seeded(session)
        employer.board, employer.board_url = board_of("acme2"), board_link(SYSTEM_A, "acme2")
        await session.flush()
        await where.seed_employer_sites(session, OWNER)
        await session.refresh(site)
        assert site.url == board_link(SYSTEM_A, "acme2") and site.on


async def test_a_site_the_owner_added_is_never_switched_off_this_way(js):
    async with db.session_factory()() as session:
        employer, site = await _seeded(session)
        site.added_by = where.OWNER_ADDED
        employer.ats, employer.board, employer.board_url, employer.careers_url = None, {}, None, None
        await session.flush()
        await where.seed_employer_sites(session, OWNER)
        await session.refresh(site)
        assert site.on and site.off_note is None
