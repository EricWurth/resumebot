"""Figure `site_learning` (docs/PRD.md path 50.5, G3; the owner, 2026-12-03): the day's site projects (started, ended,
learned, given up), their rounds, the dollars each cost, the days from a site's add to its first skill, the sites
learned again and the sites still waiting. Door only. Fakes only: the test database, made-up addresses."""

from datetime import UTC, datetime, timedelta

from app import db
from app.jobsearch import figures
from app.jobsearch.figures import site_learning
from app.jobsearch.models import AgentSpend
from app.jobsearch.work import hours
from app.models.work import TrailEvent
from app.sites import oversight
from app.sites.models import Project, ReviewReport, Site, SiteSkill
from tests.support import OWNER

NOW = datetime(2026, 12, 3, 9, 0, tzinfo=UTC)
DAY = hours.day_of(NOW)
START, END = hours.day_start(DAY), hours.day_end(DAY)
INSIDE = START + timedelta(hours=3)


async def _figure():
    async with db.session_factory()() as session:
        return await site_learning.section(session, OWNER, DAY, START, END)


async def _site(n: int, added: datetime) -> Site:
    return Site(owner=OWNER, url=f"https://site{n}.example.test/jobs", kind="employer", created_at=added)


def _project(site: Site, *, began: datetime = INSIDE, ended: datetime | None = INSIDE, summary: str | None = None):
    return Project(owner=OWNER, site_id=site.id, title="Learn it", outcome="Read it", created_at=began,
                   finished_at=ended, finish_summary=summary)


def _accepted(project: Project, at: datetime) -> TrailEvent:
    return TrailEvent(owner=OWNER, at=at, actor="app", who="resumebot", event="project_finished", sentence="done",
                      link_kind="project", link_id=project.id)


async def _three(session):
    """Two projects that succeeded and one given up, all ended inside the day."""
    sites = [await _site(i, START - timedelta(days=2 * (i + 1))) for i in range(3)]
    session.add_all(sites)
    await session.flush()
    won = [_project(sites[0]), _project(sites[1])]
    lost = _project(sites[2])
    session.add_all([*won, lost])
    await session.flush()
    session.add_all([_accepted(p, INSIDE) for p in won])
    return sites, won, lost


async def test_a_day_with_no_site_project_says_nothing(js):
    assert await _figure() is None


async def test_two_learned_and_one_given_up_count_by_what_ended(js):
    async with db.session_factory()() as session:
        await _three(session)
        await session.commit()
    door = (await _figure()).door
    assert door["projects"] == {"started": 3, "ended": 3, "succeeded": 2, "given_up": 1}


async def test_a_rested_project_ended_but_is_neither_learned_nor_given_up(js):
    async with db.session_factory()() as session:
        site = await _site(1, START - timedelta(days=1))
        session.add(site)
        await session.flush()
        session.add(_project(site, summary=oversight.RESTED_REASON))
        await session.commit()
    assert (await _figure()).door["projects"] == {"started": 1, "ended": 1, "succeeded": 0, "given_up": 0}


async def test_the_dollars_of_site_and_review_sessions_are_shared_by_the_projects_that_ended(js):
    async with db.session_factory()() as session:
        await _three(session)
        for kind, usd in (("site", 2.0), ("site_review", 1.0), ("analyst", 50.0)):
            session.add(AgentSpend(owner=OWNER, session_id=kind, kind=kind, cost_usd=usd, at=INSIDE))
        session.add(AgentSpend(owner=OWNER, session_id="old", kind="site", cost_usd=9.0, at=START - timedelta(days=1)))
        await session.commit()
    assert (await _figure()).door["usd_per_project"] == 1.0


async def test_the_rounds_are_the_reports_written_in_the_day(js):
    async with db.session_factory()() as session:
        _, won, _ = await _three(session)
        for version, at in ((1, INSIDE), (2, INSIDE), (3, START - timedelta(days=1))):
            session.add(ReviewReport(owner=OWNER, project_id=won[0].id, plan_version=version, verdict="iterate",
                                     summary="s", created_at=at))
        await session.commit()
    assert (await _figure()).door["rounds"] == 2


async def test_days_to_readable_is_the_median_from_add_to_a_sites_first_skill(js):
    async with db.session_factory()() as session:
        two, four, old = (await _site(1, INSIDE - timedelta(days=2)), await _site(2, INSIDE - timedelta(days=4)),
                          await _site(3, START - timedelta(days=10)))
        session.add_all([two, four, old])
        await session.flush()
        session.add_all([
            SiteSkill(owner=OWNER, site_id=two.id, version=1, created_at=INSIDE),
            SiteSkill(owner=OWNER, site_id=four.id, version=1, created_at=INSIDE),
            # a first skill made before the day, and a later version made in it, are not first reads of the day
            SiteSkill(owner=OWNER, site_id=old.id, version=1, created_at=START - timedelta(days=1)),
            SiteSkill(owner=OWNER, site_id=old.id, version=2, created_at=INSIDE),
        ])
        await session.commit()
    assert (await _figure()).door["days_to_readable"] == 3.0


async def test_a_site_that_had_been_learned_before_and_is_tried_again_is_a_relearn(js):
    async with db.session_factory()() as session:
        site = await _site(1, START - timedelta(days=30))
        session.add(site)
        await session.flush()
        first = _project(site, began=START - timedelta(days=9), ended=START - timedelta(days=9))
        again = _project(site)
        session.add_all([first, again])
        await session.flush()
        session.add(_accepted(first, START - timedelta(days=9)))
        await session.commit()
    assert (await _figure()).door["relearns"] == 1


async def test_sites_with_no_project_ended_yet_are_waiting(js, monkeypatch):
    """Edited 2026-12-08 (bug hunt 18; docs/PRD.md 50.5a): `waiting` is the count now, so the test says it is now."""
    from tests.support import pin_clock

    pin_clock(monkeypatch, INSIDE)
    async with db.session_factory()() as session:
        await _three(session)
        session.add_all([await _site(7, START - timedelta(days=1)), await _site(8, START - timedelta(days=1))])
        await session.commit()
    assert (await _figure()).door["waiting"] == 2


async def test_a_past_day_does_not_show_the_sites_waiting_now(js, monkeypatch):
    from tests.support import pin_clock

    pin_clock(monkeypatch, END + timedelta(days=3))
    async with db.session_factory()() as session:
        await _three(session)
        session.add(await _site(7, START - timedelta(days=1)))
        await session.commit()
    assert (await _figure()).door["waiting"] is None


async def test_the_figure_is_in_the_nights_measures(js):
    async with db.session_factory()() as session:
        await _three(session)
        await session.commit()
    async with db.session_factory()() as session:
        got = await figures.door(session, OWNER, DAY, START, END)
    assert got["site_learning"]["projects"]["succeeded"] == 2
