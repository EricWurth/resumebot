"""A First Impression role marked to be read next is sourced at once by code, and one that cannot be sourced holds no
read place (the owner, 2026-11-25: roles at 80 and 90 in First Impression that could not be read because the mark
was not a request to source). Every name here is made up, and no test reaches the network."""

from sqlalchemy import select

from app import db
from app.jobsearch import stages
from app.jobsearch.models import SOURCE_NEXT, Opportunity
from app.jobsearch.postings import sourced as sourcing
from app.jobsearch.research import analysis, line
from app.trail import service as trail
from tests.builders import browser_world, counted
from tests.jobsearch.made_up_sites_b import example_system_address
from tests.jobsearch.test_browser_work import _get, _role
from tests.jobsearch.test_pipeline_deck import _balance, _fit, _marked, _statuses, _world
from tests.jobsearch.test_pipeline_deck import _role as _deck_role
from tests.support import DEFAULT_OWNER as OWNER

POSTING = example_system_address("initech{n}", "40{n}")


async def test_source_held_sources_an_unsourced_first_impression_role_carrying_the_read_next_mark(js):
    await browser_world()
    rid = await _role(1, status=stages.FIRST_IMPRESSION, url=POSTING.format(n=1), apply_url=POSTING.format(n=1),
                      board_url=None, analysis={line.READ_NEXT: True})
    other = await _role(2, status=stages.FIRST_IMPRESSION, url=POSTING.format(n=2), apply_url=POSTING.format(n=2),
                        board_url=None)
    async with db.session_factory()() as session:
        assert await sourcing.source_held(session, OWNER) == 1
        await session.commit()
    assert (await _get(Opportunity, rid)).sourced_at is not None
    assert (await _get(Opportunity, other)).sourced_at is None, "a role with no mark is not asked for"


def _unsourced(slug: str, **more) -> Opportunity:
    return _deck_role(slug, stages.FIRST_IMPRESSION, sourced_at=None, source_url=None, source_kind=None, **more)


async def test_unsourced_marked_roles_take_no_read_place_and_sourced_candidates_are_marked(js):
    """Edited on purpose (docs/PRD.md 24.15b, 1; the owner, 2026-11-28): with no bar only as many of the best roles as
    there are open seats are challengers, and an unsourced role takes a seat of that window as it will take a read seat
    once sourced, so two seats held the two unsourced roles and left the sourced ones unmarked; four seats hold all
    four, and the sourced ones are marked beside the requests to source."""
    await _world(4, _unsourced("u1", analysis={line.READ_NEXT: True}),
                 _unsourced("u2", analysis={line.READ_NEXT: True}),
                 _deck_role("s1", stages.FIRST_IMPRESSION), _deck_role("s2", stages.FIRST_IMPRESSION),
                 ranks={"u1": 90, "u2": 88, "s1": 70, "s2": 60})
    async with db.session_factory()() as session:
        await _balance(session)
        await session.commit()
    marked = await _marked()
    assert {"s1", "s2"} <= marked, "the read places go to the sourced candidates"
    assert {"u1", "u2"} <= marked, "the unsourced roles keep their mark, which is their request to be sourced"


async def test_a_marked_role_the_browser_gave_up_on_holds_no_place_and_keeps_its_mark_and_its_note(js):
    await _world(1, _unsourced("stuck", analysis={line.READ_NEXT: True}, browser_note="client employer unnamed"),
                 _deck_role("s1", stages.FIRST_IMPRESSION), ranks={"stuck": 90, "s1": 70})
    async with db.session_factory()() as session:
        await _balance(session)
        await session.commit()
    assert "s1" in await _marked()
    async with db.session_factory()() as session:
        row = await session.scalar(select(Opportunity).where(Opportunity.slug == "stuck"))
        assert line.READ_NEXT in (row.analysis or {}) and SOURCE_NEXT not in (row.analysis or {})
        assert row.browser_note and row.status == stages.FIRST_IMPRESSION


async def test_a_sourced_role_waiting_for_its_posting_text_takes_no_read_place_and_the_next_challenger_is_marked(js):
    """A role whose source's text could not be read waits for the text (PRD 39.30): its place would be dead, since
    `line.startable` only starts a role with no analysis state, so the places go to the roles below it."""
    await _world(2, _deck_role("nt", stages.FIRST_IMPRESSION, analysis_state=analysis.NO_TEXT),
                 _deck_role("s1", stages.FIRST_IMPRESSION), _deck_role("s2", stages.FIRST_IMPRESSION),
                 _deck_role("s3", stages.FIRST_IMPRESSION), ranks={"nt": 95, "s1": 80, "s2": 70, "s3": 60})
    async with db.session_factory()() as session:
        await _balance(session)
        await session.commit()
    assert await _marked() == {"s1", "s2"}, "the top role waits for text and holds no read place"


async def _full_deck_world() -> None:
    """Ready size 1, deck size 1: one role in each place, and two unread challengers, both ranked below the weakest
    on deck (fit 70), so while both places are full neither is marked: only a freed seat marks one."""
    await _world(
        1, _deck_role("ready", stages.READY_TO_LAUNCH, **counted(), **_fit(90)),
        _deck_role("deck", stages.SECOND_IMPRESSION, **counted(), **_fit(70)),
        _deck_role("best", stages.FIRST_IMPRESSION), _deck_role("weak", stages.FIRST_IMPRESSION),
        ranks={"best": 60, "weak": 20}, ready_to_launch_size=1, second_impression_size=1)


async def test_when_the_owner_moves_a_ready_role_to_applied_second_impression_moves_up_and_is_refilled(js):
    """The owner, 2026-11-25: 'if i were to apply to something. I'd expect second impression to move up - but we'd
    have to grab and score something from first impression at that point' (PRD 24.15). The read may wait for
    off-peak: the mark is the request, no session starts here."""
    await _full_deck_world()
    async with db.session_factory()() as session:
        await _balance(session)
        await session.commit()
    assert await _marked() == set(), "both places are full and no challenger beats the weakest on deck"
    async with db.session_factory()() as session:
        ready = await session.scalar(select(Opportunity).where(Opportunity.slug == "ready"))
        ready.status = stages.APPLIED
        await trail.record(session, OWNER, event="role_moved", sentence="You moved it.", actor="person",
                           link=("opportunity", ready.id))
        await session.commit()
    async with db.session_factory()() as session:
        await _balance(session)
        await session.commit()
    held = await _statuses()
    assert held["deck"] == stages.READY_TO_LAUNCH, "the top Second Impression role moves up"
    assert await _marked() == {"best"}, "the best unread challenger is marked to be read, to refill Second Impression"


async def test_when_a_gate_closes_a_ready_role_second_impression_moves_up_and_is_refilled(js):
    await _full_deck_world()
    async with db.session_factory()() as session:
        await _balance(session)
        await session.commit()
    async with db.session_factory()() as session:
        ready = await session.scalar(select(Opportunity).where(Opportunity.slug == "ready"))
        ready.status = stages.GATED_OUT
        await session.commit()
    async with db.session_factory()() as session:
        await _balance(session)
        await session.commit()
    assert (await _statuses())["deck"] == stages.READY_TO_LAUNCH
    assert await _marked() == {"best"}, "the freed Second Impression seat is refilled by the best unread challenger"
