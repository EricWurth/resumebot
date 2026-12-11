"""The owner door's `link.close` (docs/PRD.md path 50 and 24.10): a bare Added link, a posting the owner added by its
link that nothing has named and no role holds, is closed: kept, out of Added links, the reason in Activity. Every link
and name is made up; nothing touches the network."""

import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import func, select

from app import db
from app.jobsearch import ats
from app.jobsearch.judged import ROLES
from app.jobsearch.models import ADDED_LINK, JobPosting
from app.jobsearch.owner_actions import runner
from app.jobsearch.pipeline import from_posting
from app.jobsearch.postings import role_postings
from app.models.work import TrailEvent
from tests.jobsearch.example_world import example_world  # noqa: F401  (the fixture)
from tests.jobsearch.test_owner_actions import _snapshot
from tests.support import OWNER

pytestmark = pytest.mark.usefixtures("js", "example_world")

LINK = "https://jobs.example.test/jobs/7001"


async def _posting(link: str = LINK, *, role=None, closed=False, company=ADDED_LINK, system=ats.OWNER) -> uuid.UUID:
    now = datetime.now(UTC)
    async with db.session_factory()() as session:
        posting = JobPosting(
            owner=OWNER, employer_id=role_postings.source_id(OWNER, system), ats=system, ext_id=link,
            match_key=f"{company}|{link}", company=company, title=link.removeprefix("https://"), url=link,
            links=[link], first_seen=now, last_seen=now, filtered_at=now, route=ROLES, opportunity_id=role,
            closed_at=now if closed else None)
        session.add(posting)
        await session.commit()
        return posting.id


async def _row(posting_id) -> JobPosting:
    async with db.session_factory()() as session:
        row = await session.get(JobPosting, posting_id, populate_existing=True)
        assert row is not None
        return row


async def _waiting() -> int:
    async with db.session_factory()() as session:
        return await session.scalar(select(func.count()).select_from(JobPosting).where(
            *from_posting.waiting_added_where(OWNER))) or 0


async def _close(ref, note: str = "", *, dry: bool = False) -> dict:
    return await runner.do(OWNER, "link.close", {"posting": ref, "note": note}, dry_run=dry)


async def test_a_bare_added_link_is_closed_kept_and_gone_from_added_links():
    posting = await _posting()
    assert await _waiting() == 1
    got = await _close(str(posting), "a dead link")
    assert got["ok"] is True and got["result"]["closed"] is True
    row = await _row(posting)
    assert row.closed_at is not None and row.url == LINK, "closed and kept"
    assert await _waiting() == 0


async def test_the_link_names_the_posting_too_and_activity_holds_the_reason():
    await _posting()
    await _close(LINK + "/", "a dead link")
    async with db.session_factory()() as session:
        lines = [e.sentence for e in (await session.scalars(select(TrailEvent))).all()]
    assert any("added link" in x and "jobs.example.test/jobs/7001" in x and "a dead link" in x for x in lines), lines


async def test_a_dry_run_writes_nothing_and_says_what_it_would_close():
    posting = await _posting()
    before = await _snapshot(skip=("js_action_runs",))
    got = await _close(str(posting), "a dead link", dry=True)
    assert got["dry_run"] is True and "close the added link" in got["said"]
    assert await _snapshot(skip=("js_action_runs",)) == before
    assert (await _row(posting)).closed_at is None


async def test_a_posting_that_has_a_role_is_refused_and_unchanged():
    from tests.builders import analysis_setup
    ids = await analysis_setup()
    posting = await _posting(role=next(iter(ids.values())))
    got = await _close(str(posting))
    assert got["ok"] is False and "has a role" in str(got)
    assert (await _row(posting)).closed_at is None


async def test_a_posting_not_in_added_links_is_refused():
    posting = await _posting("https://jobs.example.test/jobs/8", company="Umbrella Works", system="feedsys")
    got = await _close(str(posting))
    assert got["ok"] is False and "not in Added links" in str(got)
    assert (await _row(posting)).closed_at is None


async def test_an_already_closed_posting_is_refused_and_two_calls_close_it_once():
    posting = await _posting()
    assert (await _close(str(posting)))["ok"] is True
    first = (await _row(posting)).closed_at
    again = await _close(str(posting))
    assert again["ok"] is False and "closed already" in str(again)
    assert (await _row(posting)).closed_at == first


async def test_an_unknown_posting_is_refused():
    got = await _close(str(uuid.uuid4()))
    assert got["ok"] is False and "no posting" in str(got)
