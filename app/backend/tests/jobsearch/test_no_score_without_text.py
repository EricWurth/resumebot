"""No score and no First Impression without the posting's text (the owner, 2026-11-30, docs/PRD.md 24.24): "I don't
understand how its getting any kind of score with just a title. Thats not enough finroamtion." "Fix both. thats a huge
priority". A role the app holds no text of the posting of (the posting's own description, from its page or its feed:
never a listing row's blurb, a search result's snippet or a title) has no number, no rank counts for it, it waits in
Followup needed, and it is no challenger. Everything is made up."""

import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import select

from app import db
from app.jobsearch import stages
from app.jobsearch.browser import reader as br
from app.jobsearch.browser import takeable
from app.jobsearch.fit import scoring
from app.jobsearch.models import JobPosting, Opportunity
from app.jobsearch.pipeline import deck as pipeline
from app.jobsearch.pipeline import lifecycle
from app.jobsearch.pipeline import row as role_row
from app.jobsearch.postings import raw_copies
from app.jobsearch.postings import text as posting_text
from app.jobsearch.research import rank
from app.models.work import TrailEvent
from tests.builders import browser_world, rank_roles
from tests.jobsearch.example_world import example_world  # noqa: F401 (used through pytestmark)
from tests.jobsearch.test_browser_work import _role as browser_role
from tests.support import DEFAULT_OWNER, OWNER, POSTING_WORDS, PROFILE, load_profile

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)

pytestmark = pytest.mark.usefixtures("example_world")


def _role(slug: str, status: str = stages.FIRST_IMPRESSION, **more) -> Opportunity:
    return Opportunity(**{
        "owner": OWNER, "slug": slug, "company": f"Firm {slug}", "title": f"Lead {slug}", "origin": "scout",
        "match_key": f"firm {slug}|lead {slug}", "status": status, "found": date.today(), "posted": date.today(),
        **more})


async def _world(*roles: Opportunity, ranked: dict[str, int] | None = None, text: bool = False) -> dict[str, uuid.UUID]:
    """The made-up profile, these roles, and a Haiku rank for each in `ranked` (by slug), none given a text unless
    `text` (the test helper that ranks a role gives it one by default; here the rank is made as the ranker makes it)."""
    async with db.session_factory()() as session:
        await load_profile(session, OWNER, settings={**PROFILE["settings"], "second_impression_size": 1})
        session.add_all(roles)
        await session.flush()
        ids = {r.slug: r.id for r in roles}
        await rank_roles(session, {ids[s]: fit for s, fit in (ranked or {}).items()}, text=text)
        await session.commit()
        return ids


async def _status() -> dict[str, str]:
    async with db.session_factory()() as session:
        return {r.slug: r.status for r in await session.scalars(select(Opportunity))}


async def test_a_ranked_role_with_no_text_of_its_posting_has_no_rank_and_one_with_text_keeps_it(js):
    ids = await _world(_role("blurb"), _role("text", description=POSTING_WORDS), ranked={"blurb": 92, "text": 70})
    async with db.session_factory()() as session:
        assert await pipeline.ranks(session, OWNER) == {ids["text"]: 70}, "no text: its rank counts for nothing"
        assert (await pipeline.ranked(session, OWNER)).estimates == {ids["text"]: 70}
        assert await pipeline.ranked_ids(session, OWNER) == {ids["text"]}


async def test_a_role_a_read_said_has_no_text_has_no_rank_though_it_holds_a_description(js):
    ids = await _world(_role("none", description=POSTING_WORDS, analysis_state="no_text"), ranked={"none": 80})
    async with db.session_factory()() as session:
        assert await pipeline.ranks(session, OWNER, [ids["none"]]) == {}


async def test_a_posting_that_holds_only_a_listing_item_is_not_the_roles_text_and_a_page_read_is(js):
    """A listing row's blurb (an `item` row of a posting a scout or a board reported) is no text; the posting's own page
    or answer (a `detail` row) is, whole."""
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        blurb, page = _role("blurb"), _role("page")
        session.add_all([blurb, page])
        await session.flush()
        for role in (blurb, page):
            posting = JobPosting(owner=OWNER, employer_id=uuid.uuid4(), ats="scout", ext_id=role.slug, company="Firm",
                                 title=role.title, first_seen=NOW, last_seen=NOW, links=[], opportunity_id=role.id)
            session.add(posting)
            await session.flush()
            if role is blurb:
                await raw_copies._keep_report(session, posting, {"title": role.title}, reader="scout",
                                              text=POSTING_WORDS * 3, kind=raw_copies.ITEM)
            else:
                await raw_copies._keep_report(session, posting, {"title": role.title}, reader="browser:page",
                                              text=POSTING_WORDS * 3, kind=raw_copies.DETAIL)
        await session.commit()
        got = set(await session.scalars(select(Opportunity.slug).where(posting_text.role_holds_posting_text_sql())))
    assert got == {"page"}


async def test_the_unranked_roles_leave_out_a_role_with_no_text_of_its_posting_even_with_a_copy(js):
    """A cleansed copy can be made from a listing row's blurb, and the old pull ranked it: it is not posting text."""
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        blurb = _role("blurb", status=stages.CLEANSED_DATA, description=None)
        session.add(blurb)
        await session.flush()
        posting = JobPosting(owner=OWNER, employer_id=uuid.uuid4(), ats="scout", ext_id="blurb", company="Firm",
                             title=blurb.title, first_seen=NOW, last_seen=NOW, links=[], opportunity_id=blurb.id)
        session.add(posting)
        await session.flush()
        await raw_copies._keep_report(session, posting, {"title": blurb.title}, reader="scout",
                                      text=POSTING_WORDS * 3, kind=raw_copies.ITEM)
        await session.commit()
        assert await rank.unranked(session, OWNER, 1) == []


async def test_settle_moves_a_first_impression_role_with_no_text_to_followup_needed_and_says_why_and_closes_nothing(js):
    ids = await _world(_role("blurb"), _role("text", description=POSTING_WORDS), _role("done", stages.APPLIED),
                       ranked={"blurb": 92, "text": 70})
    async with db.session_factory()() as session:
        assert await pipeline.advance(session, OWNER) == 1
        await session.commit()
    assert await _status() == {"blurb": stages.FOLLOWUP_NEEDED, "text": stages.FIRST_IMPRESSION,
                               "done": stages.APPLIED}
    async with db.session_factory()() as session:
        [said] = list(await session.scalars(select(TrailEvent).where(
            TrailEvent.link_id == ids["blurb"], TrailEvent.event == "left_first_impression_no_text")))
        assert "no text of its posting" in said.sentence and "Followup needed" in said.sentence
        assert not list(await session.scalars(select(TrailEvent).where(
            TrailEvent.link_id == ids["text"], TrailEvent.event == "left_first_impression_no_text")))
        assert await pipeline.advance(session, OWNER) == 0, "settled: nothing moves again"


async def test_the_stored_number_of_a_role_moved_out_of_first_impression_for_want_of_text_is_worked_out_again(js):
    """The estimate the role showed (92) is gone at the next refresh: the move marks the role for it."""
    from app.jobsearch.pipeline import stored_order

    ids = await _world(_role("blurb", queue_points=92), ranked={"blurb": 92})
    async with db.session_factory()() as session:
        assert await pipeline.advance(session, OWNER) == 1
        await stored_order.settle(session, OWNER)
        await session.commit()
        assert (await session.get(Opportunity, ids["blurb"])).queue_points == 0


async def test_a_role_that_comes_to_hold_its_text_goes_the_normal_way_to_first_impression(js):
    ids = await _world(_role("blurb"), ranked={"blurb": 80})
    async with db.session_factory()() as session:
        await pipeline.advance(session, OWNER)
        await session.commit()
    assert await _status() == {"blurb": stages.FOLLOWUP_NEEDED}
    async with db.session_factory()() as session:  # its text comes: the rank (of its copy) stands again
        (await session.get(Opportunity, ids["blurb"])).description = POSTING_WORDS
        await session.commit()
        assert await pipeline.advance(session, OWNER) == 1
        await session.commit()
    assert await _status() == {"blurb": stages.FIRST_IMPRESSION}


async def test_the_card_of_a_role_with_no_text_shows_no_number_no_bonus_and_no_estimate(js):
    ids = await _world(_role("blurb", fit=4, fit_breakdown={"math": 1, "percent": 80, "asks": []}),
                       _role("text", description=POSTING_WORDS), ranked={"blurb": 92, "text": 70})
    async with db.session_factory()() as session:
        blurb = await role_row.row(session, OWNER, ids["blurb"])
        text = await role_row.row(session, OWNER, ids["text"])
    assert (blurb["score"], blurb["score_estimate"], blurb["first_hours_bonus"], blurb["fit_pct"]) == (
        None, False, 0, None), "the scout's own fit is no number either"
    assert text["score"] == 70 + text["first_hours_bonus"] and text["score_estimate"] is True


async def test_a_role_with_no_text_is_no_challenger_whatever_number_is_stored_for_it(js):
    ids = await _world(_role("blurb", queue_points=90), _role("text", description=POSTING_WORDS, queue_points=80))
    async with db.session_factory()() as session:
        assert await takeable.challengers(session, OWNER, 1) == {ids["text"]: 80}


async def test_the_chase_takes_roles_with_no_text_youngest_first_whatever_number_they_once_had(js):
    """The chase for the posting text orders Followup needed roles as the app always has (youngest posting first), not
    by a listing estimate (`queue_points`); a starred role is read first."""
    from app.jobsearch.postings import chase

    await browser_world()
    today = date.today()
    link = "https://careers.example.test/jobs/{}"
    old = await browser_role(1, url=link.format(1), status="followup_needed", posted=today - timedelta(days=2),
                             queue_points=95)
    young = await browser_role(2, url=link.format(2), status="followup_needed", posted=today, queue_points=5)
    mid = await browser_role(3, url=link.format(3), status="followup_needed", posted=today - timedelta(days=1),
                             queue_points=60)
    starred = await browser_role(4, url=link.format(4), status="followup_needed", posted=today - timedelta(days=2),
                                 favorited_at=NOW)
    async with db.session_factory()() as session:
        rows = await chase.wanted(session, DEFAULT_OWNER, Opportunity.sourced_at.is_(None),
                                  order_by=(br._youngest().desc(), Opportunity.created_at.desc()))
    listed = [r.id for r in rows]
    assert [i for i in listed if i in (young, mid, old)] == [young, mid, old], "youngest first, not by number"
    assert starred in listed and br.is_read_first(next(r for r in rows if r.id == starred))


def test_a_role_with_no_text_of_its_posting_is_not_placed_by_a_rank_alone():
    from app.jobsearch.pipeline.lifecycle import Facts, stage_of

    assert stage_of(Facts(stages.CLEANSED_DATA, copy=lifecycle.cleansed.MIN_TEXT, ranked=True, has_text=False)) == (
        stages.FOLLOWUP_NEEDED)
    assert stage_of(Facts(stages.CLEANSED_DATA, copy=lifecycle.cleansed.MIN_TEXT, ranked=True)) == (
        stages.FIRST_IMPRESSION)
    assert stage_of(Facts(stages.FIRST_IMPRESSION, ranked=True, has_text=False, read=True)) == (
        stages.FIRST_IMPRESSION), "a read of it is a read"


async def test_the_analysis_summary_holds_no_role_that_has_no_text_because_none_is_a_challenger(js):
    from app.jobsearch.missions.kinds import analyse

    await _world(_role("blurb", queue_points=90), _role("deck", stages.SECOND_IMPRESSION, queue_points=10,
                                                       description=POSTING_WORDS))
    async with db.session_factory()() as session:
        assert await analyse.held_words(session, OWNER) == "No challenger was held."


def test_no_other_list_shows_a_scout_fit_for_a_role_still_getting_ready():
    """The employer pane, the search, a site's roles and the role's panel send no number for a role in Followup needed
    (the scout's fit is from a search result); a role past its first read keeps its fit (PRD 24.24)."""
    waiting = _role("wait", stages.FOLLOWUP_NEEDED, fit=88)
    read = _role("read", stages.SECOND_IMPRESSION, fit=61)
    span = (0, 100)
    assert scoring.own_fit(waiting) is None
    assert scoring.own_percent(waiting, span) is None
    assert scoring.own_fit(read) == 61
    assert scoring.own_percent(read, span) == scoring.percent_of(read, span)
