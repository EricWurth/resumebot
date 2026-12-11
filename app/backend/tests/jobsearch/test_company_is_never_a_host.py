"""A role's company is never a website host (docs/PRD.md 32.3l, 2.58.1): a posting whose company is only the host of its
own link makes a role under its employer's name, and a role already stored with a host shows its employer's name.
Made-up data only."""

import uuid

from sqlalchemy import select

from app import db
from app.jobsearch.employers import core as employers
from app.jobsearch.measures.pay_place import match_key
from app.jobsearch.models import Opportunity
from app.jobsearch.pipeline import from_posting as role_from_posting
from app.jobsearch.pipeline import row as role_row
from app.jobsearch.stages import LANDING_ZONE
from tests.jobsearch.test_no_host_named_employers import _posting
from tests.sites.builders import SYSTEM_A, board_link, board_of
from tests.support import OWNER, load_profile

HOST = "careers.vendor.example.test"


async def test_a_role_made_from_a_host_named_posting_is_stored_under_its_employers_name(js):
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        acme = await employers.find_or_make(session, OWNER, "Acme")
        acme.ats, acme.board, acme.board_url = SYSTEM_A, board_of("acme"), board_link(SYSTEM_A, "acme")
        await session.flush()
        link = board_link(SYSTEM_A, "acme")
        session.add(_posting(1, link.split("/")[2], link))
        await session.flush()
        assert await role_from_posting.make_roles(session, OWNER) == 1
        (role,) = (await session.scalars(select(Opportunity))).all()
        assert role.employer_id == acme.id
        assert role.company == "Acme", "the role's company is its employer's name, not the link's host"


async def test_a_role_made_from_a_host_named_posting_whose_path_names_the_employer_is_stored_under_that_name(js):
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        link = board_link(SYSTEM_A, "globex-health")
        session.add(_posting(1, link.split("/")[2], link))
        await session.flush()
        assert await role_from_posting.make_roles(session, OWNER) == 1
        (role,) = (await session.scalars(select(Opportunity))).all()
        assert role.company == "Globex Health" and role.employer_id is not None


async def test_a_company_the_posting_names_is_stored_as_it_is(js):
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        session.add(_posting(1, "Order.co", "https://jobs.vendor.example.test/jobs/1"))
        await session.flush()
        await role_from_posting.make_roles(session, OWNER)
        (role,) = (await session.scalars(select(Opportunity))).all()
        assert role.company == "Order.co"


async def test_a_stored_role_with_a_host_as_company_shows_its_employers_name(js):
    async with db.session_factory()() as session:
        acme = await employers.find_or_make(session, OWNER, "Acme")
        role = Opportunity(
            id=uuid.uuid4(), owner=OWNER, slug="x", company=HOST, title="Lead", status=LANDING_ZONE,
            url=f"https://{HOST}/acme/jobs/9", match_key=match_key(HOST, "Lead"), origin="scout",
            employer_id=acme.id)
        session.add(role)
        await session.flush()
        await load_profile(session, OWNER)
        shown = await role_row.row(session, OWNER, role.id)
        assert shown["company"] == "Acme"
        cards = [c for col in await role_row.columns(session, OWNER) for c in col["cards"]]
        assert [c["company"] for c in cards if c["id"] == str(role.id)] == ["Acme"]
        assert role.company == HOST, "the stored column is not rewritten"


async def test_a_stored_role_with_a_host_and_no_employer_shows_what_it_has(js):
    async with db.session_factory()() as session:
        role = Opportunity(
            id=uuid.uuid4(), owner=OWNER, slug="x", company=HOST, title="Lead", status=LANDING_ZONE,
            url=f"https://{HOST}/jobs/9", match_key="k1", origin="scout")
        session.add(role)
        await session.flush()
        await load_profile(session, OWNER)
        assert (await role_row.row(session, OWNER, role.id))["company"] == HOST


async def test_a_real_company_name_is_shown_as_stored(js):
    async with db.session_factory()() as session:
        acme = await employers.find_or_make(session, OWNER, "Acme")
        role = Opportunity(
            id=uuid.uuid4(), owner=OWNER, slug="x", company="Acme Holdings", title="Lead", status=LANDING_ZONE,
            url=f"https://{HOST}/jobs/9", match_key="k1", origin="scout", employer_id=acme.id)
        session.add(role)
        await session.flush()
        await load_profile(session, OWNER)
        assert (await role_row.row(session, OWNER, role.id))["company"] == "Acme Holdings"
