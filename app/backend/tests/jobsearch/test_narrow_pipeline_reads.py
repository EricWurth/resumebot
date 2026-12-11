"""The pipeline turn reads only the roles it uses (the engine's night CPU: it read every rank and every cleansed copy
the owner holds, most of them of gated out and gone quiet roles, to serve a few thousand roles it settles or ranks).
Each narrowing returns, for the roles its caller uses, what the whole read returned. Made-up data only."""

import uuid

from sqlalchemy import event, select

from app import db
from app.jobsearch import stages
from app.jobsearch.browser import go_checks
from app.jobsearch.models import Opportunity
from app.jobsearch.pipeline import deck, lifecycle
from app.jobsearch.postings import cleansed
from app.timeutil import owner_today
from tests.builders import rank_roles
from tests.jobsearch.test_go_link_and_employer_gap import _days, _made
from tests.jobsearch.test_lifecycle import _legacy_roles, _statuses
from tests.support import OWNER

CLOSED = (stages.GATED_OUT, stages.GONE_QUIET)


async def _world_with_closed_roles() -> dict[str, uuid.UUID]:
    """Looked-at roles and closed roles, all holding a posting copy; every one of them holds a rank."""
    await _legacy_roles("first", status=stages.FIRST_IMPRESSION)
    await _legacy_roles("new", status=stages.LANDING_ZONE)
    for status in CLOSED:
        await _legacy_roles(f"{status}-1", f"{status}-2", status=status)
    async with db.session_factory()() as session:
        by_slug = {r.slug: r.id for r in await session.scalars(select(Opportunity))}
        await lifecycle.cleanse_missing(session, OWNER, list(by_slug.values()))
        await rank_roles(session, {i: 50 for i in by_slug.values()})
        await session.commit()
    return by_slug


async def test_ranked_ids_for_the_stages_settle_tests_leave_out_the_closed_roles_ranks(js):
    ids = await _world_with_closed_roles()
    async with db.session_factory()() as session:
        everyone = await deck.ranked_ids(session, OWNER)
        looked_at = await deck.ranked_ids(session, OWNER, lifecycle.LOOKED_AT)
    assert {ids[f"{s}-{n}"] for s in CLOSED for n in (1, 2)} <= everyone, "the whole read still holds the closed roles"
    assert looked_at == {ids["first"], ids["new"]} == everyone & {
        i for i in ids.values() if i not in {ids[f"{s}-{n}"] for s in CLOSED for n in (1, 2)}}


async def test_advance_asks_for_the_ranks_of_the_looked_at_roles_alone(js, monkeypatch):
    await _world_with_closed_roles()
    asked: list = []
    real = deck.ranked_ids

    async def watched(session, owner, statuses=None):
        asked.append(statuses)
        return await real(session, owner, statuses)

    monkeypatch.setattr(deck, "ranked_ids", watched)
    async with db.session_factory()() as session:
        await deck.advance(session, OWNER)
        await session.commit()
    assert asked == [lifecycle.LOOKED_AT]


async def test_settle_reads_the_copies_of_the_looked_at_roles_and_moves_what_it_moved_before(js, monkeypatch):
    ids = await _world_with_closed_roles()
    async with db.session_factory()() as session:
        whole = await cleansed.current_for_roles(session, OWNER)
        narrow = await lifecycle._copies_of_looked_at(session, OWNER)
    looked = {ids["first"], ids["new"]}
    assert narrow == {i: c for i, c in whole.items() if i in looked} and len(narrow) == 2
    assert len(whole) > len(narrow), "the world holds copies of closed roles the narrow read leaves"

    async def whole_owner(*args, **kwargs):
        raise AssertionError("settle read the copy of every role the owner holds")

    monkeypatch.setattr(cleansed, "current_for_roles", whole_owner)
    async with db.session_factory()() as session:
        moved = await deck.advance(session, OWNER)
        await session.commit()
    assert moved >= 1
    got = await _statuses()
    assert got["new"] != stages.LANDING_ZONE, "a role with text and a copy moves on, as before"
    assert got["gated_out-1"] == stages.GATED_OUT and got["gone_quiet-2"] == stages.GONE_QUIET


async def test_the_snapshot_holds_the_estimates_of_the_deck_roles_alone(js):
    await _legacy_roles("deck", status=stages.FIRST_IMPRESSION)
    await _legacy_roles("gone", status=stages.GATED_OUT)
    async with db.session_factory()() as session:
        by_slug = {r.slug: r.id for r in await session.scalars(select(Opportunity))}
        await rank_roles(session, {by_slug["deck"]: 70, by_slug["gone"]: 40})
        await session.commit()
    async with db.session_factory()() as session:
        whole = await deck.ranked(session, OWNER)
        snapshot = await deck._snapshot(session, OWNER)
    assert snapshot is not None and {r.id for r in snapshot.roles} == {by_slug["deck"]}
    assert set(whole.estimates) == {by_slug["deck"], by_slug["gone"]}
    assert snapshot.rank_of == {by_slug["deck"]: whole.estimates[by_slug["deck"]]}
    assert snapshot.gate_zeros == whole.gate_zeros & set(snapshot.rank_of)


async def test_the_employer_gap_counts_the_roles_with_an_application_move_through_a_subquery_not_an_or(js):
    await _days(60)
    day = owner_today()
    await _made("a", "Acme", "applied", 30)  # a stage of its own, no move
    await _made("b", "Acme", "gone_quiet", 3, ("applied", 10))  # moved on, the move counts
    await _made("c", "Acme", "gone_quiet", 3)  # no move, no stage: not counted
    await _made("d", "Beta", stages.CLEANSED_DATA, 3,
                ("active_discussion", 5))
    sql: list[str] = []
    engine = db.engine().sync_engine

    def note(conn, cursor, statement, *rest):
        sql.append(statement)

    async with db.session_factory()() as session:
        event.listen(engine, "before_cursor_execute", note)
        try:
            gap = await go_checks._gap(session, OWNER, go_checks.Outcome(), day)
        finally:
            event.remove(engine, "before_cursor_execute", note)
    assert gap is not None
    counted = sorted(len(v) for v in gap.last.values())
    assert counted == [1, 2], "Acme: the applied role and the one moved; Beta: the discussed role"
    grouped = [s for s in sql if "GROUP BY" in s.upper() and "stage_moves" in s.lower()]
    assert grouped and all("IS NOT NULL" not in s.upper().split("WHERE", 1)[1] for s in grouped)
