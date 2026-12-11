"""A role in Followup needed whose own Apply link is ONE posting on a host that is not a job board is followed and
read as the employer's posting (PRD 32.3), even when the employer's website is not known yet. A board's host, a careers
home page and a search page are never followed. Every host, name and link is made up; nothing reaches the network."""

import uuid

import pytest

from app import db
from app.jobsearch import stages
from app.jobsearch.browser import reader as browser_reader
from app.jobsearch.models import Opportunity
from app.jobsearch.postings import sourced as sourcing
from tests.jobsearch.made_up_sites_b import made_up_boards  # noqa: F401 (used through pytestmark)
from tests.support import OWNER

pytestmark = pytest.mark.usefixtures("made_up_boards")

BOARD = "https://www.boardone.test/jobs/view/3912345678"
OWN_POSTING = "https://jobs.example-employer.test/careers/12345"


async def _role(title: str = "Programs Lead", **more) -> uuid.UUID:
    values = {"owner": OWNER, "slug": title.lower().replace(" ", "-"), "company": "Fabrikam", "title": title,
              "match_key": f"fabrikam|{title}".lower(), "status": stages.FOLLOWUP_NEEDED, "origin": "scout",
              "location": "Remote, US", "move_type": "remote", "url": BOARD, "board_url": BOARD,
              "sourced_at": None, **more}
    async with db.session_factory()() as session:
        role = Opportunity(**values)
        session.add(role)
        await session.commit()
        return role.id


async def _stored(role_id) -> tuple[str, Opportunity]:
    async with db.session_factory()() as session:
        reply = await sourcing.source_stored(session, await session.get(Opportunity, role_id))
        await session.commit()
        return reply, await session.get(Opportunity, role_id, populate_existing=True)


async def _in_code(role_id) -> str:
    async with db.session_factory()() as session:
        reply = await sourcing.source_in_code(session, await session.get(Opportunity, role_id))
        await session.commit()
        return reply


async def test_an_apply_link_to_one_posting_on_an_unknown_employer_site_is_the_source(js):
    role_id = await _role(apply_url=OWN_POSTING)
    reply, role = await _stored(role_id)
    assert reply == sourcing.SOURCED
    assert (role.source_url, role.source_kind) == (OWN_POSTING, "employer")


async def test_source_in_code_follows_that_apply_link_too(js):
    role_id = await _role(title="Ops Lead", apply_url=OWN_POSTING)
    assert await _in_code(role_id) == sourcing.SOURCED


async def test_an_apply_link_on_a_job_boards_host_is_not_followed(js):
    role_id = await _role(apply_url="https://www.boardone.test/jobs/view/777")
    reply, role = await _stored(role_id)
    assert reply == sourcing.NOT_SOURCED and role.source_url is None


async def test_an_apply_link_that_is_a_careers_home_page_is_not_followed(js):
    role_id = await _role(apply_url="https://jobs.example-employer.test/careers")
    reply, role = await _stored(role_id)
    assert reply == sourcing.NOT_SOURCED and role.source_url is None


async def test_an_apply_link_that_is_a_search_page_is_not_followed(js):
    role_id = await _role(apply_url="https://jobs.example-employer.test/search?q=lead")
    reply, _ = await _stored(role_id)
    assert reply == sourcing.NOT_SOURCED


async def test_the_browser_queue_lists_a_role_with_such_an_apply_link_with_that_link(js):
    role_id = await _role(board_url=None, url=None, apply_url=OWN_POSTING)
    async with db.session_factory()() as session:
        items = {r["role_id"]: r for r in await browser_reader.board_roles(session, OWNER, {})}
    assert items[str(role_id)]["link"] == OWN_POSTING


async def test_the_browser_queue_keeps_the_board_link_of_a_role_with_no_apply_link(js):
    role_id = await _role(title="Ops Lead")
    async with db.session_factory()() as session:
        items = {r["role_id"]: r for r in await browser_reader.board_roles(session, OWNER, {})}
    assert items[str(role_id)]["link"] == BOARD
