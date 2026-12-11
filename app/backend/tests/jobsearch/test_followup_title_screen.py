"""The one-time title pass over Followup needed (the owner, 2026-11-30; docs/PRD.md 39.14): a role there whose title
has none of the words of the target titles is closed as Gated out with the title screen's reason, kept, with a line in
its history. Made-up titles only."""

from datetime import UTC, date, datetime

from sqlalchemy import select

from app import db
from app.jobsearch import stages
from app.jobsearch.gating import check as gating
from app.jobsearch.gating import followup_titles, regate
from app.jobsearch.models import Opportunity
from app.jobsearch.pipeline import placement
from app.models.work import TrailEvent
from app.trail import service as trail
from tests.support import OWNER, PROFILE, load_profile

NOW = datetime(2026, 11, 30, 5, 30, tzinfo=UTC)
TARGET = ["IT Project Manager"]


def _criteria(*titles):
    return {**PROFILE["criteria"], "target_roles": [{**PROFILE["criteria"]["target_roles"][0], "titles": list(titles)}]}


def _role(slug, title, status=stages.FOLLOWUP_NEEDED, **more):
    return Opportunity(**{"owner": OWNER, "slug": slug, "company": "Fabrikam", "title": title, "fit": 3,
                          "origin": "scout", "status": status, "match_key": f"fabrikam|{slug}",
                          "found": date(2026, 11, 20), **more})


async def _by_slug(session):
    return {r.slug: r for r in (await session.scalars(select(Opportunity))).all()}


async def _lines(session, role):
    return list((await session.scalars(select(TrailEvent).where(
        TrailEvent.link_kind == "opportunity", TrailEvent.link_id == role.id,
        TrailEvent.event == followup_titles.CLOSED_EVENT))).all())


async def _seed(session, **criteria_words):
    await load_profile(session, OWNER, criteria=_criteria(*TARGET))
    session.add_all([
        _role("fails", "Timekeeper - Temporary"), _role("passes", "IT Project Manager"),
        _role("second", "Senior Payroll Manager", status=stages.SECOND_IMPRESSION),
        _role("first", "Timekeeper", status=stages.FIRST_IMPRESSION),
        _role("star", "Timekeeper", favorited_at=NOW), _role("asked", "Timekeeper", ready_asked_at=NOW),
        _role("opened", "Timekeeper", go_opened_at=NOW), _role("own", "Timekeeper", origin="owner"),
        _role("tracker", "Timekeeper", origin="tracker"), _role("hand", "Timekeeper")])
    await session.flush()
    hand = (await _by_slug(session))["hand"]
    trail.add(session, OWNER, event=placement.MOVED_EVENT, actor="person", who="Owner", sentence="moved",
              link=("opportunity", hand.id))
    await session.commit()


async def test_a_followup_role_whose_title_has_none_of_the_words_is_closed_kept_with_a_history_line(js):
    async with db.session_factory()() as session:
        await _seed(session)
        done = await followup_titles.run(session, OWNER)
        await session.commit()
    assert done["closed"] == 1 and done["keeps"] == 1
    async with db.session_factory()() as session:
        roles = await _by_slug(session)
        fails = roles["fails"]
        assert fails.status == stages.GATED_OUT, "kept, never deleted"
        assert fails.screened_out_gate_id == gating.TITLE_SCREEN
        assert fails.screened_out_reason.startswith(gating.TITLE_SCREEN_SAYS.rstrip("."))
        assert fails.screened_out_by == "kind"
        [line] = await _lines(session, fails)
        assert line.sentence.startswith("Gated out:") and "PRD.md 39.14" in (line.detail or "")
        assert roles["passes"].status == stages.FOLLOWUP_NEEDED, "a title with a word stays"


async def test_roles_outside_followup_and_starred_or_hand_moved_or_own_roles_are_never_closed(js):
    async with db.session_factory()() as session:
        await _seed(session)
        done = await followup_titles.run(session, OWNER)
        await session.commit()
    assert done["skipped"] == {"starred_or_asked_first": 3, "moved_by_hand": 1, "own_origin": 2}
    async with db.session_factory()() as session:
        roles = await _by_slug(session)
        assert roles["second"].status == stages.SECOND_IMPRESSION and roles["first"].status == stages.FIRST_IMPRESSION
        for slug in ("star", "asked", "opened", "own", "tracker", "hand"):
            assert roles[slug].status != stages.GATED_OUT, slug
            assert roles[slug].screened_out_reason is None and not await _lines(session, roles[slug])
        assert [r for r in roles.values() if r.status == stages.GATED_OUT] == [roles["fails"]]


async def test_a_dry_run_changes_nothing_and_returns_counts_and_a_sample(js):
    async with db.session_factory()() as session:
        await load_profile(session, OWNER, criteria=_criteria(*TARGET))
        session.add_all([_role(f"x{i}", f"Timekeeper {i}") for i in range(130)]
                        + [_role(f"k{i}", f"IT Analyst {i}") for i in range(55)]
                        + [_role("near", "Projection Lead")])
        await session.commit()
    async with db.session_factory()() as session:
        got = await followup_titles.run(session, OWNER, dry_run=True)
        await session.rollback()
    assert (got["would_close"], got["keeps"]) == (131, 55)
    assert len(got["sample_closed"]) == 60 and len(got["closest_kept"]) == 40
    assert len({s["title"] for s in got["sample_closed"]}) == 60, "spread across the range, not the first 60"
    assert {"role", "title", "company"} == set(got["sample_closed"][0])
    assert any(s["title"] == "Projection Lead" for s in got["closest_closed"]), "it shares a stem with 'project'"
    async with db.session_factory()() as session:
        roles = (await session.scalars(select(Opportunity))).all()
        assert {r.status for r in roles} == {stages.FOLLOWUP_NEEDED}
        assert not (await session.scalars(select(TrailEvent).where(
            TrailEvent.event == followup_titles.CLOSED_EVENT))).all()


async def test_with_no_usable_title_words_nothing_is_closed(js):
    async with db.session_factory()() as session:
        await load_profile(session, OWNER, criteria={**_criteria("Manager"), "search_plan": [], "target_roles": [
            {**PROFILE["criteria"]["target_roles"][0], "name": "Director", "titles": ["Manager"]}]})  # generic
        session.add(_role("a", "Timekeeper"))
        await session.commit()
    async with db.session_factory()() as session:
        done = await followup_titles.run(session, OWNER)
        await session.commit()
        assert (done["closed"], done["keeps"], done["title_words"]) == (0, 1, 0)


async def test_a_second_run_closes_nothing_more_and_a_later_regate_keeps_the_role_until_the_words_change(js):
    async with db.session_factory()() as session:
        await _seed(session)
        await followup_titles.run(session, OWNER)
        await session.commit()
    async with db.session_factory()() as session:
        again = await followup_titles.run(session, OWNER)
        assert again["closed"] == 0
        await regate.run(session, OWNER, cause="a test asked", today=date(2026, 11, 30))
        await session.commit()
    async with db.session_factory()() as session:
        fails = (await _by_slug(session))["fails"]
        assert fails.status == stages.GATED_OUT, "a re-gate judges it by the same screen and keeps it"
        await load_profile(session, OWNER, criteria=_criteria("Timekeeper"))
        await regate.run(session, OWNER, cause="a test asked", today=date(2026, 11, 30))
        await session.commit()
    async with db.session_factory()() as session:
        assert (await _by_slug(session))["fails"].status != stages.GATED_OUT, "released when the words change"


async def test_a_screened_role_is_released_once_a_generic_only_target_title_exists_and_a_failing_one_stays(js):
    async with db.session_factory()() as session:
        await load_profile(session, OWNER, criteria=_criteria(*TARGET))
        session.add_all([_role("cos", "Chief of Staff, GTM Americas"), _role("acct", "Staff Accountant")])
        await session.commit()
        await followup_titles.run(session, OWNER)
        await session.commit()
    async with db.session_factory()() as session:
        roles = await _by_slug(session)
        assert roles["cos"].status == stages.GATED_OUT and roles["acct"].status == stages.GATED_OUT
        await load_profile(session, OWNER, criteria=_criteria(*TARGET, "Chief of Staff"))
        await regate.run(session, OWNER, cause="a test asked", today=date(2026, 11, 30))
        await session.commit()
    async with db.session_factory()() as session:
        roles = await _by_slug(session)
        assert roles["cos"].status != stages.GATED_OUT, "released: the phrase now matches"
        assert roles["acct"].status == stages.GATED_OUT, "still fails"
