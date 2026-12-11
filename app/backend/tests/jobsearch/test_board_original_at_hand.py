"""A job board's row that holds where Apply leads in its own data follows it at once, so its role never waits in
Followup needed for it; board data with no way to the original yet, and data the owner pasted in, still waits there
(the owner, 2026-11-30, docs/PRD.md 32.6a: "no reason to use that status if we can immediately grab the original
link. If we get job board data that does require legit follow up - that seems fair to still use it. Like when i pasted
in a bunch of copy/paste data"). Every name, address and sentence is made up, and nothing reaches the network or a
browser."""

from datetime import UTC, datetime

import pytest
from sqlalchemy import event, select

from app import db
from app.jobsearch import ats, stages
from app.jobsearch.employers import core as employers
from app.jobsearch.measures.pay_place import match_key
from app.jobsearch.models import Employer, JobPosting, Opportunity
from app.jobsearch.pipeline import from_posting as role_from_posting
from app.jobsearch.pipeline import lifecycle
from tests.builders import browser_world, items, make_the_queue
from tests.conftest import roles_are_sourced_unless_the_test_says_not
from tests.jobsearch.made_up_sites_b import made_up_boards  # noqa: F401 (used through pytestmark)
from tests.support import DEFAULT_OWNER as OWNER
from tests.support import load_profile

pytestmark = pytest.mark.usefixtures("the_queue_is_made_before_a_hand_out", "map_window_open", "made_up_boards")

NOW = datetime(2026, 11, 30, 22, 0, tzinfo=UTC)
BOARD = "https://www.boardtwo.test/viewjob?jk=abc123def45{n}"
OTHER_BOARD = "https://www.boardthree.test/jobs/view/90{n}"
ORIGINAL = "https://careers.northwind.test/job/R-{n}/Programs-Director"
CAREERS_ROOT = "https://careers.northwind.test/"


@pytest.fixture(autouse=True)
def roles_are_not_sourced_by_the_test_hook():
    """The suite sources every role a test makes (`tests/conftest.py`); here the code's own sourcing is looked at."""
    event.remove(Opportunity, "before_insert", roles_are_sourced_unless_the_test_says_not)
    yield
    event.listen(Opportunity, "before_insert", roles_are_sourced_unless_the_test_says_not)


async def _made(n: int, link: str, apply_url: str | None, system: str = ats.BROWSER) -> tuple[Opportunity, Employer]:
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        employer = await employers.find_or_make(session, OWNER, "Fabrikam")
        employer.website = "https://www.northwind.test"  # a careers page is kept only on the employer's own site
        title = f"Programs Director {n}"
        row = JobPosting(owner=OWNER, employer_id=employer.id, ats=system, ext_id=f"p{n}", company="Fabrikam",
                         title=title, match_key=match_key("Fabrikam", title), location="Remote", work_mode="remote",
                         url=link, apply_url=apply_url, first_seen=NOW, last_seen=NOW, filtered_at=NOW, route="roles",
                         links=[link])
        session.add(row)
        await session.flush()
        await role_from_posting.make_roles(session, OWNER)
        await lifecycle.settle(session, OWNER, set())
        await session.commit()
        return await session.get(Opportunity, row.opportunity_id), await session.get(Employer, employer.id)


async def test_a_board_row_whose_data_gives_the_employers_posting_follows_it_at_once_and_waits_in_landing_zone(js):
    role, _ = await _made(1, BOARD.format(n=1), ORIGINAL.format(n=1))
    assert (role.source_url, role.source_kind) == (ORIGINAL.format(n=1), "employer") and role.sourced_at is not None
    assert role.status == stages.LANDING_ZONE, "its employer's page is read: nothing to follow up"
    assert (role.board_url, role.apply_url) == (BOARD.format(n=1), ORIGINAL.format(n=1)), (
        "the board's link is kept as the board link; Apply's address beside it")
    async with db.session_factory()() as session:
        posting = await session.scalar(select(JobPosting).where(JobPosting.opportunity_id == role.id))
    assert posting.url == BOARD.format(n=1), "the board's link stays the posting's key"


async def test_a_board_row_whose_apply_address_is_the_employers_site_root_adds_the_career_site_and_stays_unsourced(js):
    role, employer = await _made(2, BOARD.format(n=2), CAREERS_ROOT)
    assert employer.careers_url == CAREERS_ROOT, "the next night's full read covers it"
    assert role.sourced_at is None and role.status == stages.FOLLOWUP_NEEDED


async def test_a_board_row_whose_apply_address_is_another_board_is_skipped_and_stays_in_followup_needed(js):
    role, employer = await _made(3, BOARD.format(n=3), OTHER_BOARD.format(n=3))
    assert role.sourced_at is None and role.status == stages.FOLLOWUP_NEEDED
    assert employer.careers_url is None


async def test_a_board_row_with_no_way_to_the_original_yet_stays_in_followup_needed_with_a_source_item(js):
    await browser_world(extra_sites=False)
    role, _ = await _made(4, BOARD.format(n=4), None)
    assert role.sourced_at is None and role.status == stages.FOLLOWUP_NEEDED
    await make_the_queue(NOW)
    assert [i.role_id for i in await items(kind="source")] == [role.id], "code first, then the allowed Apply click"


async def test_data_the_owner_pasted_in_stays_in_followup_needed_whatever_address_it_holds(js):
    role, _ = await _made(5, BOARD.format(n=5), ORIGINAL.format(n=5), system=ats.IMPORT)
    assert role.sourced_at is None and role.status == stages.FOLLOWUP_NEEDED
