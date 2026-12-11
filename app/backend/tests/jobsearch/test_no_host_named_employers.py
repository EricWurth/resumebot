"""No employer is made from a job system's host or a link's slug (docs/PRD.md 32.3, 2.54.4): a company that is only the
host of the posting's own link names a server, so the role goes to the employer that holds the link's board, else to
none and is kept as it is. A name a posting gives of itself is an employer as before. Made-up data only."""

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

from sqlalchemy import select

from app import db
from app.jobsearch import ats
from app.jobsearch.employers import core as employers
from app.jobsearch.measures.pay_place import match_key
from app.jobsearch.models import Employer, JobPosting, Opportunity
from app.jobsearch.pipeline import from_posting as role_from_posting
from app.jobsearch.postings import index as postings
from app.jobsearch.stages import LANDING_ZONE
from tests.sites.builders import SYSTEM_A, board_link, board_of
from tests.support import EXAMPLE_SYSTEM, OWNER, load_profile

NOW = datetime(2026, 10, 20, 5, 0, tzinfo=UTC)


def _posting(n, company, url):
    title = f"Programs Director {n}"
    return JobPosting(
        owner=OWNER, employer_id=uuid.uuid4(), ats=EXAMPLE_SYSTEM, ext_id=f"p{n}", company=company, title=title,
        match_key=match_key(company, title), location="Remote", work_mode="remote", url=url, first_seen=NOW,
        last_seen=NOW, filtered_at=NOW, route="roles", links=[])


async def _names(session) -> set[str]:
    return {e.name for e in (await session.scalars(select(Employer).where(Employer.owner == OWNER))).all()}


async def test_a_company_that_is_only_the_links_host_makes_no_employer_and_the_role_is_kept(js):
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        session.add(_posting(1, "careers.vendor.example.test", "https://careers.vendor.example.test/jobs/1"))
        await session.flush()
        assert await role_from_posting.make_roles(session, OWNER) == 1
        (role,) = (await session.scalars(select(Opportunity))).all()
        assert role.employer_id is None and role.company == "careers.vendor.example.test"
        assert await _names(session) == set()


async def test_a_host_named_posting_goes_to_the_employer_that_holds_the_links_board(js):
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        acme = await employers.find_or_make(session, OWNER, "Acme")
        acme.ats, acme.board, acme.board_url = SYSTEM_A, board_of("acme"), board_link(SYSTEM_A, "acme")
        await session.flush()
        link = board_link(SYSTEM_A, "acme")
        host = link.split("/")[2]
        session.add(_posting(1, host, link))
        await session.flush()
        assert await role_from_posting.make_roles(session, OWNER) == 1
        (role,) = (await session.scalars(select(Opportunity))).all()
        assert role.employer_id == acme.id
        assert await _names(session) == {"Acme"}


async def test_a_company_the_posting_names_is_an_employer_even_when_it_looks_like_an_address(js):
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        session.add(_posting(1, "Order.co", "https://jobs.vendor.example.test/jobs/1"))
        await session.flush()
        assert await role_from_posting.make_roles(session, OWNER) == 1
        assert await _names(session) == {"Order.co"}


async def test_a_job_site_posting_with_no_company_is_named_by_its_customer_never_by_a_vendors_word_or_a_bare_host(js):
    # Edited in 2.55.1 (PRD 32.3l). Old (2.54.4): no name from a link at all. New: the customer part of the link
    # names it, but a job system's own domain word, a generic word and a bare host never do.
    root = "https://" + ats.SYSTEMS[SYSTEM_A].domains[0] + "/help"
    assert ats.customer_name(board_link(SYSTEM_A, "acme-labs")) == "Acme Labs"
    assert ats.customer_name("https://careers.globex-health.test/jobs/1") == "Globex Health"
    assert ats.customer_name(root) is None, "a job system's own domain word is no customer"
    assert ats.customer_name(board_link(SYSTEM_A, "careers")) is None, "a generic word is no customer"
    assert ats.customer_name("https://careers.example.test/jobs/1") is None, "a reserved name is no customer"
    async with db.session_factory()() as session:
        for url, name in ((board_link(SYSTEM_A, "acme-labs"), "Acme Labs"), (root, "vendor.example.test")):
            listing = SimpleNamespace(postings=[{"ext_id": "1", "title": "Lead", "url": url}])
            (item,) = postings._listed(listing, company="vendor.example.test", company_from_postings=True)
            item.name = url.split("/")[2]
            await postings._named_by_link(session, OWNER, [item], True)
            assert item.name == (name if name != "vendor.example.test" else url.split("/")[2])


async def test_a_posting_named_by_a_link_is_the_existing_employer_whose_name_the_link_carries(js):
    async with db.session_factory()() as session:
        existing = await employers.find_or_make(session, OWNER, "Acme Labs")
        await session.flush()
        link = board_link(SYSTEM_A, "acmelabs")
        found, said = await employers.of_link_or_name(session, OWNER, [link])
        assert found is not None and found.id == existing.id and said is None, "a squashed slug is no twin"
        assert await _names(session) == {"Acme Labs"}


async def test_linking_roles_makes_no_employer_from_the_host_of_the_roles_own_link(js):
    async with db.session_factory()() as session:
        session.add(Opportunity(
            id=uuid.uuid4(), owner=OWNER, slug="x", company="careers.vendor.example.test", title="Lead",
            status=LANDING_ZONE, url="https://careers.vendor.example.test/jobs/9", match_key="k1", origin="scout"))
        await session.flush()
        await employers.link_roles(session, OWNER)
        (role,) = (await session.scalars(select(Opportunity))).all()
        assert role.employer_id is None
        assert await _names(session) == set()


async def test_the_analysts_hand_in_makes_no_employer_from_the_roles_host(js):
    from app.jobsearch.research import analysis
    async with db.session_factory()() as session:
        role = Opportunity(
            id=uuid.uuid4(), owner=OWNER, slug="x", company="careers.vendor.example.test", title="Lead",
            status=LANDING_ZONE, url="https://careers.vendor.example.test/jobs/9", match_key="k1", origin="scout")
        session.add(role)
        await session.flush()
        # the same call the hand-in makes when the role has no employer
        found = await employers.find_or_make(session, OWNER, role.company,
                                             links=(role.url, role.apply_url, role.board_url))
        assert found is None and await _names(session) == set()
        assert "links=(role.url, role.apply_url, role.board_url)" in open(analysis.__file__, encoding="utf-8").read()


async def _employer_reads(session, first: int, rows: int, link: str) -> int:
    """How many whole-owner employer reads `make_roles` makes for this many host-named postings."""
    from sqlalchemy import event

    for n in range(first, first + rows):
        session.add(_posting(n, link.split("/")[2], link))
    await session.flush()
    seen: list[str] = []

    def _count(conn, cursor, statement, *_):
        if "FROM js_employers" in statement and statement.rstrip().endswith("WHERE js_employers.owner = ?"):
            seen.append(statement)

    engine = (await session.connection()).sync_connection  # this session's own connection: no other task counts
    event.listen(engine, "before_cursor_execute", _count)
    try:
        assert await role_from_posting.make_roles(session, OWNER) == rows
    finally:
        event.remove(engine, "before_cursor_execute", _count)
    return len(seen)


async def test_a_batch_reads_the_owners_employers_once_however_many_host_named_rows_it_has(js):
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        acme = await employers.find_or_make(session, OWNER, "Acme")
        acme.ats, acme.board = SYSTEM_A, board_of("acme")
        await session.flush()
        link = board_link(SYSTEM_A, "acme")
        await _employer_reads(session, 30, 1, link)  # warms what a first batch loads once for the process
        small = await _employer_reads(session, 1, 2, link)
        large = await _employer_reads(session, 10, 8, link)
        assert small == large
        roles = (await session.scalars(select(Opportunity))).all()
        assert len(roles) == 11 and all(r.employer_id == acme.id for r in roles)
