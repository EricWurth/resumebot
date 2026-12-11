"""A browser scan of an employer's own site that hands in a posting with no text: its address is the original, so its
role is Sourced to it at once and waits in Landing Zone while its page is read; it never waits in Followup needed
(the owner, 2026-11-30, docs/PRD.md 32.6a). A board row, a scout's or the owner's data is as before. Every name,
address and sentence is made up, and nothing reaches the network or a browser."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import event

from app import db
from app.jobsearch import ats, stages
from app.jobsearch.employers import core as employers
from app.jobsearch.measures.pay_place import match_key
from app.jobsearch.models import BrowserItem, JobPosting, Opportunity
from app.jobsearch.pipeline import from_posting as role_from_posting
from app.jobsearch.pipeline import lifecycle
from app.jobsearch.postings import text as posting_text
from app.sites import registry
from tests.builders import WORKER, browser_world, hand_back, items, lease, make_the_queue
from tests.conftest import roles_are_sourced_unless_the_test_says_not
from tests.jobsearch.made_up_sites_b import example_system_address, made_up_boards  # noqa: F401
from tests.support import DEFAULT_OWNER as OWNER
from tests.support import EXAMPLE_SYSTEM, load_profile

pytestmark = pytest.mark.usefixtures("the_queue_is_made_before_a_hand_out", "map_window_open", "made_up_boards")

NOW = datetime(2026, 11, 30, 22, 0, tzinfo=UTC)
OWN = "https://careers.northwind.test/job/R-{n}/Programs-Director"
BOARD = "https://www.boardtwo.test/viewjob?jk=abc123def45{n}"

@pytest.fixture(autouse=True)
def roles_are_not_sourced_by_the_test_hook():
    """The suite sources every role a test makes (`tests/conftest.py`); here the code's own sourcing is looked at."""
    event.remove(Opportunity, "before_insert", roles_are_sourced_unless_the_test_says_not)
    yield
    event.listen(Opportunity, "before_insert", roles_are_sourced_unless_the_test_says_not)


NORMAL = 1  # `queue._spec`'s priority: neither the owner's asks (0) nor the backlog (`pace.BACKLOG`)


async def _post(session, n: int, link: str, system: str) -> JobPosting:
    employer = await employers.find_or_make(session, OWNER, "Fabrikam")
    title = f"Programs Director {n}"
    row = JobPosting(owner=OWNER, employer_id=employer.id, ats=system, ext_id=f"p{n}", company="Fabrikam",
                     title=title, match_key=match_key("Fabrikam", title), location="Remote", work_mode="remote",
                     url=link, first_seen=NOW, last_seen=NOW, filtered_at=NOW, route="roles", links=[link])
    session.add(row)
    await session.flush()
    return row


async def _made_and_settled(*postings: tuple[int, str, str]) -> list[Opportunity]:
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        rows = [await _post(session, n, link, system) for n, link, system in postings]
        await role_from_posting.make_roles(session, OWNER)
        await lifecycle.settle(session, OWNER, set())
        await session.commit()
        return [await session.get(Opportunity, r.opportunity_id) for r in rows]


async def _get(role_id) -> Opportunity:
    async with db.session_factory()() as session:
        return await session.get(Opportunity, role_id)


async def test_a_scan_posting_of_an_employers_site_with_no_text_makes_a_sourced_role_that_waits_in_landing_zone(js):
    [role] = await _made_and_settled((1, OWN.format(n=1), ats.BROWSER))
    assert (role.source_url, role.source_kind) == (OWN.format(n=1), "employer") and role.sourced_at is not None
    assert role.status == stages.LANDING_ZONE, "its text is read in the page browser: nothing to follow up"


async def test_a_scan_posting_on_a_job_system_with_no_text_makes_a_sourced_role_that_waits_in_landing_zone(js):
    """R-ROL-07: a posting on an employer's board at a job system is the original, as an employer's own site is."""
    link = example_system_address("northwind", "R-7")
    [role] = await _made_and_settled((7, link, ats.BROWSER))
    assert (role.source_url, role.source_kind) == (link, "employer") and role.sourced_at is not None
    assert role.status == stages.LANDING_ZONE


async def test_a_job_systems_bare_board_root_is_never_taken_as_a_roles_source(js):
    """R-ROL-07 (the owner, 2026-12-07): the board's own home address is the listing, not a posting."""
    template = registry.current().get(EXAMPLE_SYSTEM).address["board_url"][0]["template"]
    [role] = await _made_and_settled((8, template.format(slug="northwind"), ats.BROWSER))
    assert role.sourced_at is None and role.source_url is None
    assert role.status == stages.FOLLOWUP_NEEDED


async def test_a_job_board_row_a_scout_find_and_an_address_of_no_one_posting_stay_in_followup_needed(js):
    roles = await _made_and_settled((2, BOARD.format(n=2), ats.BROWSER), (3, OWN.format(n=3), ats.SCOUT),
                                    (4, "https://careers.northwind.test/", ats.BROWSER))
    assert [r.status for r in roles] == [stages.FOLLOWUP_NEEDED] * 3
    assert [r.sourced_at for r in roles] == [None] * 3, "a board row, a scout's, and no one posting's address"


async def test_a_reading_role_is_read_at_normal_priority_and_when_its_tries_are_spent_is_closed_as_noise(js):
    await browser_world(extra_sites=False)
    [role] = await _made_and_settled((5, OWN.format(n=5), ats.BROWSER))
    await make_the_queue(NOW)
    [item] = await items(kind="read")
    assert (item.role_id, item.priority, item.code_only) == (role.id, NORMAL, False), "not the backlog"
    for day in range(3):
        when = NOW + timedelta(days=day)
        item_id = await lease("read", str(role.id), WORKER, when)
        await hand_back(WORKER, item_id, "unreadable", now=when + timedelta(seconds=30), note="only a preview shows")
        async with db.session_factory()() as session:
            await lifecycle.settle(session, OWNER, set())
            await session.commit()
        now = await _get(role.id)
        assert now.status == (stages.GONE_QUIET if day == 2 else stages.LANDING_ZONE), (day, now.status)
    assert now.ended_reason == "noise", "tries spent: Followup needed's close, not a wait there"
    assert (await _get(role.id)).browser_note is None
    async with db.session_factory()() as session:
        assert (await session.get(BrowserItem, item.id)).state == "stuck", "never handed out again"


async def test_the_reading_role_whose_text_came_goes_on_to_cleansed_data_as_every_role_does(js):
    [role] = await _made_and_settled((6, OWN.format(n=6), ats.BROWSER))
    body = "Lead the programs team and report to the board on the yearly plan. " * 12
    async with db.session_factory()() as session:
        mine = await session.get(Opportunity, role.id)
        assert await posting_text.take(session, mine, posting_text.Capture(body)) == posting_text.FETCHED
        await lifecycle.settle(session, OWNER, set())
        assert (await session.get(Opportunity, role.id)).status == stages.CLEANSED_DATA
