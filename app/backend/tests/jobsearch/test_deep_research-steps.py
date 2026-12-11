"""Deep review of the browser queue, lane L8 (findings 2, 14, 15): a failed employer research is held out until a later
owner's day; a failed rank batch is not built again at once; two idle runners are not woken for two roles on one site.
Every name here is made up."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest

from app import db
from app.jobsearch import stages
from app.jobsearch.models import Employer, HandOut, Opportunity, ParseJob
from app.jobsearch.research import analysis, rank
from app.jobsearch.research import employer as R
from app.jobsearch.states import ParseKind, ParseState
from app.jobsearch.work import hand_outs
from tests.builders import analysis_setup
from tests.employer_builders import make_employer, make_role
from tests.jobsearch.example_world import example_world  # noqa: F401  (the fixture)
from tests.support import OWNER

pytestmark = pytest.mark.usefixtures("example_world")


async def test_an_employer_whose_research_failed_is_not_picked_again_the_same_owner_day(js):
    async with db.session_factory()() as session:
        employer = await make_employer(session, "Failing Co")
        session.add(make_role(employer, "Lead", stages.SECOND_IMPRESSION))
        await session.commit()
        ident = employer.id
    async with db.session_factory()() as session:
        employer = await session.get(Employer, ident)
        await R._give_up(session, employer, "no session managed to send its report")
        await session.commit()
    async with db.session_factory()() as session:
        now = datetime.now(UTC)
        assert await R.picks(session, OWNER, None, 90, now) == [], "failed today: held out"
        later = [e.name for e in await R.picks(session, OWNER, None, 90, now + timedelta(days=2))]
        assert later == ["Failing Co"], "a later owner's day: it is tried again"


async def _rank_job(state: str, finished: datetime | None, role: uuid.UUID) -> None:
    async with db.session_factory()() as session:
        session.add(ParseJob(owner=OWNER, kind=ParseKind.RANK, role_id="rank:1", state=state, finished_at=finished,
                             fields={"items": [{"role_id": str(role)}]}))
        await session.commit()


async def test_roles_of_a_rank_job_that_failed_today_are_held_and_an_older_failure_is_not(js):
    today_role, old_role, open_role = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    now = datetime.now(UTC)
    await _rank_job(ParseState.FAILED, now, today_role)
    await _rank_job(ParseState.FAILED, now - timedelta(days=2), old_role)
    await _rank_job(ParseState.WAITING, None, open_role)
    async with db.session_factory()() as session:
        assert await rank._open_roles(session, OWNER, now) == {str(today_role), str(open_role)}


async def test_two_idle_runners_are_not_offered_two_roles_on_one_site(js):
    links = {"Fabrikam": "https://www.board.test/jobs/view/1", "Initech": "https://www.board.test/jobs/view/2",
             "Hooli": "https://careers.hooli.example.test/jobs/3"}
    ids = await analysis_setup()
    async with db.session_factory()() as session:
        for name, url in links.items():
            role = await session.get(Opportunity, ids[name])
            role.url = url
            await analysis.start(session, OWNER, role)
        session.add(HandOut(owner=OWNER, kind=hand_outs.ANALYSIS, items=[str(ids["Fabrikam"])], runner="r1",
                            lease_until=datetime.now(UTC) + timedelta(minutes=5)))
        await session.commit()
    async with db.session_factory()() as session:
        offered = await analysis.roles(session, OWNER)
        assert offered == [ids["Hooli"]], "Fabrikam is claimed for runner one: its site is in use for the next"
        mine = await analysis.roles(session, OWNER, mine=[ids["Fabrikam"]])
        assert set(mine) == {ids["Hooli"], ids["Initech"]}, "the claim's own session is not held off by its own role"
