"""A pass over many roles asks `js_sites` for the owner's job board hosts once, not once for each role.

The sourcing sweep, the schedule's look at waiting analyses and the research's read-ahead each called
`follow.job_board_hosts` per role, and every call parses every site's address. The answers must not change. Every name
here is made up."""

import re

from app import db
from app.jobsearch import stages
from app.jobsearch.employers import follow
from app.jobsearch.models import Opportunity
from app.jobsearch.postings import sourced as sourcing
from app.jobsearch.research import analysis
from app.sites.models import SEARCH, Site
from app.timeutil import utc_now
from tests.jobsearch.test_board_loads import statements
from tests.support import OWNER, load_profile

ROLES = 4


def _site_reads(seen: list[str]) -> int:
    return len([q for q in seen if re.search(r"FROM js_sites\b", q)])


async def _world(*, sourced: bool = False, state: str | None = None) -> list:
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        now = utc_now()
        session.add(Site(owner=OWNER, url="https://board0.example.test/jobs", kind="job_board", list_name=SEARCH,
                         created_at=now))
        roles = [Opportunity(owner=OWNER, slug=f"r{n}", company=f"Co{n}", title="Programs Lead",
                             match_key=f"co{n}|programs lead", status=stages.SECOND_IMPRESSION, origin="scout",
                             url=f"https://board0.example.test/jobs/{n}", board_url=f"https://board0.example.test/jobs/{n}",
                             sourced_at=now if sourced else None, analysis_state=state) for n in range(ROLES)]
        session.add_all(roles)
        await session.commit()
        return [r.id for r in roles]


async def test_the_sweep_in_one_transaction_asks_for_the_hosts_once(js, monkeypatch):
    async def no_gates(session, owner):  # the gates read the hosts for themselves (`gate_facts`): not this pass's
        return None

    monkeypatch.setattr(sourcing, "_gate_first", no_gates)
    await _world()
    async with db.session_factory()() as session:
        with statements() as seen:
            said = await sourcing._sweep_in_session(session, OWNER)
        await session.rollback()
    assert said["looked"] == ROLES
    assert _site_reads(seen) == 1


async def test_source_stored_with_the_hosts_passed_in_says_what_it_said_and_asks_nothing(js):
    ids = await _world()
    async with db.session_factory()() as session:
        role = await session.get(Opportunity, ids[0])
        hosts = await follow.job_board_hosts(session, OWNER)
        with statements() as seen:
            passed = await sourcing.source_stored(session, role, hosts)
        assert not _site_reads(seen)
        await session.rollback()
    async with db.session_factory()() as session:
        role = await session.get(Opportunity, ids[0])
        assert await sourcing.source_stored(session, role) == passed
        await session.rollback()


async def test_predicted_source_with_the_hosts_passed_in_says_what_it_said_and_asks_nothing(js):
    ids = await _world()
    async with db.session_factory()() as session:
        role = await session.get(Opportunity, ids[0])
        hosts = await follow.job_board_hosts(session, OWNER)
        with statements() as seen:
            passed = await sourcing.predicted_source(session, role, {}, hosts)
        assert not _site_reads(seen)
        assert await sourcing.predicted_source(session, role, {}) == passed
        await session.rollback()


async def test_the_look_at_waiting_roles_asks_for_the_hosts_once(js):
    await _world(sourced=False, state=analysis.NO_TEXT)
    async with db.session_factory()() as session:
        with statements() as seen:
            await analysis.resume_waiting(session, OWNER)
        await session.rollback()
    assert _site_reads(seen) <= 1
