"""Roles of one posting are merged (the owner, 2026-12-03: yes, a dry-run count first, every role kept with its
reason; docs/PRD.md 32.6): `followup.merge_duplicates` closes the Followup needed roles that share a posting address
with another, as Duplicate, with a line naming the kept role. Made-up names and links."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from app import db
from app.jobsearch import stages
from app.jobsearch.models import Employer, Opportunity
from app.jobsearch.owner_actions.registry import REGISTRY, Ctx
from app.jobsearch.postings import followup_audit, followup_merge
from app.models.work import TrailEvent
from tests.jobsearch.test_owner_actions import _snapshot
from tests.support import OWNER

SHARED = "https://jobs.example.test/posting/2002"
T0 = datetime(2026, 11, 1, 12, tzinfo=UTC)


def _role(slug, n, *, link=None, employer=None, **more):
    return Opportunity(**{"owner": OWNER, "slug": slug, "company": "Fabrikam", "title": "Programs Director", "fit": 3,
                          "origin": "scout", "status": stages.FOLLOWUP_NEEDED, "match_key": f"fabrikam|{slug}",
                          "employer_id": employer, "source_url": link, "created_at": T0 + timedelta(hours=n),
                          **more})


async def _seed(session):
    session.add_all([
        _role("old", 0, link=SHARED), _role("twin", 1, link=SHARED + "?utm_source=x"),
        _role("third", 2, link=SHARED + "/"),
        _role("starred_twin", 3, link=SHARED, favorited_at=T0),
        _role("loner", 4, link="https://jobs.example.test/posting/3003"),
        _role("other_city", 5, link=None, location="Oakfield, OH"),
    ])
    await session.commit()


async def _by_slug(session):
    return {r.slug: r for r in (await session.scalars(select(Opportunity))).all()}


async def test_a_dry_run_changes_nothing_and_says_what_it_would_close(js):
    async with db.session_factory()() as session:
        await _seed(session)
    before = await _snapshot()
    async with db.session_factory()() as session:
        got = await followup_merge.run(session, OWNER, dry_run=True)
    assert got["would_close"] == 3 and got["groups"] == 1 and got["held_by_owner"] == 0, "the starred twin is kept"
    assert len(got["pairs"]) == 3 and "example.test" not in repr(got)
    assert await _snapshot() == before


async def test_two_roles_sharing_a_link_close_one_with_the_reason_and_a_note_naming_the_kept_role(js):
    async with db.session_factory()() as session:
        session.add_all([_role("first", 0, link=SHARED), _role("second", 1, link=SHARED + "/")])
        await session.commit()
        got = await followup_merge.run(session, OWNER)
        await session.commit()
        by = await _by_slug(session)
        line = (await session.scalars(select(TrailEvent).where(
            TrailEvent.event == followup_merge.EVENT, TrailEvent.link_id == by["second"].id))).one()
    assert got["closed"] == 1 and got["remaining"] == 0
    assert by["first"].status == stages.FOLLOWUP_NEEDED, "the oldest stays"
    assert by["second"].status == stages.GONE_QUIET and by["second"].ended_reason == stages.DUPLICATE
    assert str(by["first"].id) in (line.detail or ""), "the line names the kept role"


async def test_the_role_with_a_text_is_kept_over_an_older_one(js):
    async with db.session_factory()() as session:
        session.add_all([_role("bare", 0, link=SHARED),
                         _role("texted", 1, link=SHARED, description="A whole posting.")])
        await session.commit()
        await followup_merge.run(session, OWNER)
        by = await _by_slug(session)
    assert by["texted"].status == stages.FOLLOWUP_NEEDED and by["bare"].ended_reason == stages.DUPLICATE


async def test_a_role_the_owner_touched_is_never_closed(js):
    async with db.session_factory()() as session:
        await _seed(session)
        by = await _by_slug(session)
        by["third"].notes = "my own note"
        await session.commit()
        got = await followup_merge.run(session, OWNER)
        await session.commit()
        by = await _by_slug(session)
    assert by["starred_twin"].status == stages.FOLLOWUP_NEEDED and by["third"].status == stages.FOLLOWUP_NEEDED
    assert by["starred_twin"].ended_reason is None and by["third"].ended_reason is None
    assert got["closed"] == 2 and by["twin"].ended_reason == stages.DUPLICATE
    assert got["held_by_owner"] == 1


async def test_running_twice_changes_nothing_more_and_the_followup_count_drops_by_the_closed_number(js):
    async with db.session_factory()() as session:
        await _seed(session)
        before = len(await _followup(session))
        first = await followup_merge.run(session, OWNER)
        await session.commit()
        mid = len(await _followup(session))
    after_first = await _snapshot()
    async with db.session_factory()() as session:
        second = await followup_merge.run(session, OWNER)
        await session.commit()
    assert first["closed"] == 3 and before - mid == 3
    assert second["closed"] == 0 and await _snapshot() == after_first
    async with db.session_factory()() as session:
        assert (await followup_audit.count(session, OWNER))["total"] == mid


async def _followup(session):
    return (await session.scalars(select(Opportunity).where(Opportunity.status == stages.FOLLOWUP_NEEDED))).all()


async def test_one_call_closes_at_most_the_cap_and_says_how_many_remain(js, monkeypatch):
    monkeypatch.setattr(followup_merge, "CAP", 2)
    async with db.session_factory()() as session:
        session.add_all([_role(f"r{i}", i, link=SHARED) for i in range(6)])
        await session.commit()
        got = await followup_merge.run(session, OWNER)
        await session.commit()
        again = await followup_merge.run(session, OWNER)
    assert got["closed"] == 2 and got["remaining"] == 3
    assert again["closed"] == 2 and again["remaining"] == 1


async def test_roles_of_different_employers_with_one_link_are_not_merged(js):
    async with db.session_factory()() as session:
        one, two = Employer(owner=OWNER, key="one", name="One Co"), Employer(owner=OWNER, key="two", name="Two Co")
        session.add_all([one, two])
        await session.flush()
        session.add_all([_role("a", 0, link=SHARED, employer=one.id), _role("b", 1, link=SHARED, employer=two.id)])
        await session.commit()
        got = await followup_merge.run(session, OWNER, dry_run=True)
    assert got["would_close"] == 0


async def test_the_action_is_a_write_with_a_dry_run_that_changes_nothing(js):
    from app.jobsearch.owner_actions import runner  # noqa: F401  (the registry is filled by importing it)

    action = REGISTRY["followup.merge_duplicates"]
    assert action.writes is True
    async with db.session_factory()() as session:
        await _seed(session)
    before = await _snapshot()
    async with db.session_factory()() as session:
        outcome = await action.run(Ctx(session=session, owner=OWNER, dry_run=True), action.inputs())
    assert outcome.result["would_close"] == 3
    assert await _snapshot() == before
