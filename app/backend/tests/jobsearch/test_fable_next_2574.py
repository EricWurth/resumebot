"""Four rules the 2.57.3 review found the code did not keep (docs/PRD.md 2.57.4). Made-up sites; no network."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app import db
from app.jobsearch import adapters, ats
from app.jobsearch.browser import items as bd
from app.jobsearch.employers import core as employers
from app.jobsearch.fetch import fault, polite
from app.jobsearch.postings import index as postings
from app.sites import skills, where
from app.sites.models import Site
from tests.support import EXAMPLE_SYSTEM, OWNER


async def _watched(session, name):
    employer = await employers.find_or_make(session, OWNER, name)
    employer.careers_url = f"https://{name.lower()}.example.test/jobs"
    employer.ats, employer.board, employer.check_directly = EXAMPLE_SYSTEM, {"slug": name.lower()}, True
    await session.flush()
    await where.seed_employer_sites(session, OWNER)
    site = (await session.scalars(select(Site).where(Site.employer_id == employer.id))).one()
    return employer, site


class _Raises:
    """A made-up job system's reader whose read fails the way the fetcher's refusals do (`polite`)."""

    def __init__(self, exc):
        self.exc = exc

    async def read(self, fetch, board):
        raise self.exc

    async def detail(self, fetch, board, posting):
        return {}


@pytest.mark.parametrize("exc", [polite.RobotsRefused("robots.txt on echo.example.test asks not to read /jobs"),
                                 polite.NotPublic("echo.example.test is not on the public internet")])
async def test_a_page_that_can_never_be_read_this_way_retires_its_skill_with_no_stop_in_force(js, monkeypatch, exc):
    """The fault is the one a night's read really builds (`postings.refresh`), not one made by hand."""
    monkeypatch.setitem(adapters.ADAPTERS, EXAMPLE_SYSTEM, _Raises(exc))
    monkeypatch.setattr(ats, "complete", lambda system, board: True)
    async with db.session_factory()() as session:
        employer, site = await _watched(session, "Echo")
        await session.commit()
        result = await postings.refresh(session, OWNER, polite.Fetcher(None, per_host_seconds=0), only=[employer],
                                        now=datetime.now(UTC))
        faults = result["faults"]
        assert [f["kind"] for f in faults] == ["refused"], "the read failed as a refusal"
        assert await where.retire_broken(session, OWNER, faults) == ["Echo"]
        assert await skills.current_skill(session, site.id) is None, "it is relearned, not kept to fail every night"


async def test_a_pace_report_that_is_ready_now_is_not_offered_as_a_wait():
    now = datetime(2026, 12, 7, 3, 0, tzinfo=UTC)
    ready = SimpleNamespace(next_at=now, domain="board.example.test")
    ahead = SimpleNamespace(next_at=now, domain="other.example.test")

    async def ask(session, taker, at, report=True):
        return [(ready, now - timedelta(seconds=5)), (ahead, now + timedelta(seconds=10))]

    async def busy(session, taker, at):
        return set()

    bd.takeable.ask, real_ask = ask, bd.takeable.ask
    bd.takeable.busy_groups, real_busy = busy, bd.takeable.busy_groups
    try:
        got = await bd._paced_ahead(None, None, now)
    finally:
        bd.takeable.ask, bd.takeable.busy_groups = real_ask, real_busy
    assert [row for row, _ in got] == [ahead], "only an item whose pace ends after now is waited for"


@pytest.mark.parametrize("words", ["the connection was refused", "ERR_CONNECTION_REFUSED", "connection refused"])
def test_a_refused_connection_is_the_site_down_as_the_light_check_says(words):
    assert fault.site_down(words)
    assert fault.judge(fault.Note(words)).whose is fault.Whose.SITE_DOWN
