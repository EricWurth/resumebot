"""A group's board recorded for one of its companies (2.54.4; PRD 32.3): the posting belongs to the employer only when
it names it; another company's goes to that company; one naming none is kept under the employer, stopped with its
reason. A board whose own name carries the employer's is read as it always was. Made-up names only."""

from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select

from app import db
from app.jobsearch import stages
from app.jobsearch.employers import core as employers
from app.jobsearch.models import Employer, JobPosting, Opportunity
from app.jobsearch.pipeline import from_posting
from app.jobsearch.postings import group_board
from app.jobsearch.postings import index as postings
from app.sites import where_view
from tests.support import EXAMPLE_SYSTEM, OWNER

NOW = datetime(2026, 12, 5, 6, 0, tzinfo=UTC)


@dataclass
class _Listing:
    postings: list[dict]


def _post(ext_id, title="Programs Lead", text="About the role.", **more):
    return {"ext_id": ext_id, "title": title, "location": "Remote", "work_mode": "remote", "comp": None,
            "comp_min": None, "comp_max": None, "posted": "2026-12-01", "url": f"https://jobs.example.test/{ext_id}",
            "apply_url": None, "text": text, "department": None, **more}


async def _member(session, board, *, parent="Holdingco"):
    if parent:
        await employers.find_or_make(session, OWNER, parent)
    employer = await employers.find_or_make(session, OWNER, "Meridian Labs")
    employer.ats, employer.board = EXAMPLE_SYSTEM, board
    await session.flush()
    return employer


async def _read(session, employer, *rows):
    counts = {"seen": 0, "new": 0, "reopened": 0}
    names = group_board.Names((await session.scalars(select(Employer))).all())
    await postings.store(session, OWNER, _Listing(list(rows)), source_id=employer.id, ats_name=employer.ats,
                         company=employer.name, now=NOW, counts=counts, sliced=True,
                         group=group_board.held(employer, names))
    await session.commit()


async def _all(session):
    return group_board.Names((await session.scalars(select(Employer))).all())


async def _rows(session):
    return {p.ext_id: p for p in (await session.scalars(select(JobPosting))).all()}


async def test_a_group_boards_posting_naming_the_member_is_the_members(js):
    async with db.session_factory()() as session:
        employer = await _member(session, {"slug": "holdingco"})
        assert group_board.parent_of(employer, await _all(session)).name == "Holdingco"
        await _read(session, employer, _post("1", company="Meridian Labs Inc"),
                    _post("2", text="Join Meridian Labs to lead programs."))
        rows = await _rows(session)
        assert rows["1"].company == "Meridian Labs" and rows["1"].filtered_by is None
        assert rows["2"].company == "Meridian Labs" and rows["2"].filtered_by is None, "its text names the employer"


async def test_a_posting_naming_a_sibling_goes_to_the_sibling(js):
    async with db.session_factory()() as session:
        employer = await _member(session, {"slug": "holdingco"})
        await _read(session, employer, _post("1", company="Sibling Works"))
        row = (await _rows(session))["1"]
        assert row.company == "Sibling Works" and row.filtered_by is None and row.employer_id == employer.id
        row.filtered_at, row.route = NOW, "roles"
        await session.commit()
        assert await from_posting.make_roles(session, OWNER) == 1
        sibling = await employers.find(session, OWNER, "Sibling Works")
        role = (await session.scalars(select(Opportunity))).one()
        assert sibling is not None and role.employer_id == sibling.id and role.company == "Sibling Works"


async def test_a_posting_naming_no_company_goes_to_the_parent_and_is_never_stopped(js):
    async with db.session_factory()() as session:
        employer = await _member(session, {"slug": "holdingco"})
        await _read(session, employer, _post("1"))
        row = (await _rows(session))["1"]
        assert row.company == "Holdingco" and row.employer_id == employer.id
        assert row.filtered_by is None and row.stop_gate_id is None and row.filtered_at is None
        await _read(session, employer, _post("1", company="Holdingco Inc"))  # the feed names the parent: the same
        assert (await _rows(session))["1"].company == "Holdingco"
        await _read(session, employer, _post("1", company="Meridian Labs"))  # it names the member now: the member's
        assert (await _rows(session))["1"].company == "Meridian Labs"


async def test_the_first_builds_stop_is_lifted_when_the_posting_is_read_again(js):
    async with db.session_factory()() as session:
        employer = await _member(session, {"slug": "holdingco"})
        await _read(session, employer, _post("1"))
        row = (await _rows(session))["1"]
        row.filtered_at, row.stop_gate_id = NOW, group_board.LINE
        row.filtered_by = "another company of its board's group"
        row.judged_by = "gate"
        await session.commit()
        await _read(session, employer, _post("1", title="Programs Lead II"))
        row = (await _rows(session))["1"]
        assert row.filtered_by is None and row.stop_gate_id is None and row.judged_by is None


async def test_an_employers_own_board_under_an_odd_slug_is_not_a_group_board_and_nothing_moves(js):
    async with db.session_factory()() as session:
        employer = await _member(session, {"slug": "zq4417"})
        names = await _all(session)
        assert group_board.parent_of(employer, names) is None
        await _read(session, employer, _post("1", company="Another Company"), _post("2"))
        rows = await _rows(session)
        assert {r.company for r in rows.values()} == {"Meridian Labs"}
        assert all(r.filtered_by is None for r in rows.values())


async def test_a_name_only_on_the_sites_part_of_an_address_makes_no_group_board(js):
    async with db.session_factory()() as session:
        employer = await _member(session, {"tenant": "zq4417", "site": "holdingco"})
        assert group_board.parent_of(employer, await _all(session)) is None


async def test_a_board_whose_name_carries_the_employers_is_read_as_before(js):
    async with db.session_factory()() as session:
        employer = await _member(session, {"slug": "meridianlabs"})
        assert group_board.parent_of(employer, await _all(session)) is None
        await _read(session, employer, _post("1", company="Another Company"), _post("2"))
        rows = await _rows(session)
        assert {r.company for r in rows.values()} == {"Meridian Labs"}
        assert all(r.filtered_by is None for r in rows.values())


async def test_a_role_already_made_moves_to_the_company_its_posting_now_names(js):
    async with db.session_factory()() as session:
        employer = await _member(session, {"slug": "holdingco"})
        await _read(session, employer, _post("1", text="Meridian Labs is hiring."))
        row = (await _rows(session))["1"]
        row.filtered_at, row.route = NOW, "roles"
        await session.commit()
        assert await from_posting.make_roles(session, OWNER) == 1
        await session.commit()
        role = (await session.scalars(select(Opportunity))).one()
        assert role.employer_id == employer.id
        await _read(session, employer, _post("1", company="Sibling Works"))
        role = (await session.scalars(select(Opportunity))).one()
        sibling = await employers.find(session, OWNER, "Sibling Works")
        assert role.company == "Sibling Works" and sibling is not None and role.employer_id == sibling.id
        assert role.status == stages.LANDING_ZONE or role.status in stages.PRE_APPLY


def test_the_label_shows_the_parent_only_for_a_group_board():
    def make(name, board, key=None):
        return type("E", (), {"id": name, "name": name, "key": key or name.lower(), "aliases": [],
                              "ats": EXAMPLE_SYSTEM, "board": board})()

    parent, group = make("Holdingco", {}), make("Meridian Labs", {"slug": "holdingco"})
    own, odd = make("Meridian Labs", {"slug": "meridianlabs"}), make("Meridian Labs", {"slug": "zq4417"})
    names = group_board.Names([parent, group])
    assert group_board.label(group, names) == "Meridian Labs (on the Holdingco group's board)"
    assert group_board.label(own, names) == "Meridian Labs"
    assert group_board.label(odd, names) == "Meridian Labs"
    assert where_view.group_board is group_board


def test_the_feeds_company_field_is_read_from_the_item_and_a_brand_object():
    from app.jobsearch.adapters._common import Posting

    item = Posting(_post("1"))
    item.raw = {"id": 1, "Brand": {"name": "Sibling Works"}}
    assert group_board.said_company(item) == "Sibling Works"
    item.raw = {"id": 1, "company_name": "  Other   Co "}
    assert group_board.said_company(item) == "Other Co"
    item.raw = {"id": 1}
    assert group_board.said_company(item) is None


async def test_a_moved_postings_gate_is_its_new_companys(js):
    from app.jobsearch.gating.check import EmployerIndex

    async with db.session_factory()() as session:
        employer = await _member(session, {"slug": "holdingco"})
        sibling = await employers.find_or_make(session, OWNER, "Sibling Works")
        rows = (await session.scalars(select(Employer))).all()
        index = EmployerIndex(rows)
        assert index.of(employer.id, "Sibling Works") is sibling
        assert index.of(employer.id, "Meridian Labs") is employer
        assert index.of(employer.id, "Unknown Co") is employer
        own = await employers.find_or_make(session, OWNER, "Other Corp")
        own.ats, own.board = EXAMPLE_SYSTEM, {"slug": "zq4417"}
        await session.flush()
        rows = (await session.scalars(select(Employer))).all()
        assert EmployerIndex(rows).of(own.id, "Sibling Works") is own, "its own board's postings do not move"


async def test_a_piece_of_a_customer_code_is_no_other_employers_name(js):
    # 2.55.1: a code of three letters, four digits and more letters; the three letters and the digits are not names.
    async with db.session_factory()() as session:
        await employers.find_or_make(session, OWNER, "Qwe")
        await employers.find_or_make(session, OWNER, "Group 4417")
        employer = await _member(session, {"tenant": "qwe4417rtyu"}, parent=None)
        assert group_board.parent_of(employer, await _all(session)) is None


async def test_a_short_name_as_the_whole_label_still_makes_a_group_board(js):
    async with db.session_factory()() as session:
        employer = await _member(session, {"tenant": "qwe"}, parent="Qwe")
        parent = group_board.parent_of(employer, await _all(session))
        assert parent is not None and parent.name == "Qwe"


async def test_a_run_of_four_letters_inside_a_code_still_carries_a_name(js):
    async with db.session_factory()() as session:
        employer = await _member(session, {"tenant": "zen1029zeta"}, parent="Zeta")
        parent = group_board.parent_of(employer, await _all(session))
        assert parent is not None and parent.name == "Zeta"


async def test_a_board_carrying_both_this_employers_name_and_anothers_is_the_employers_own(js):
    """R-RES-12: a slug that holds the parent's name and the member's is the member's own board, not a group's."""
    async with db.session_factory()() as session:
        employer = await _member(session, {"slug": "holdingco-meridianlabs"})
        assert group_board.parent_of(employer, await _all(session)) is None
