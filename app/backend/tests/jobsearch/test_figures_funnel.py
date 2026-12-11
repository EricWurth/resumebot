"""Figure `funnel` (docs/PRD.md path 50.5, G10): per day, the roles that entered each stage, the days in a stage, the
roles lost to the age gate, and the open roles stalled over STALLED_DAYS. Door only: no screen reads it. Made-up
roles, fixed times."""

from datetime import UTC, date, datetime, timedelta

from app import db
from app.jobsearch import stages
from app.jobsearch.figures import funnel
from app.jobsearch.models import STAGE_MOVES_AT, Opportunity, StageMove
from tests.support import OWNER

DAY = date(2026, 11, 10)
START = datetime(2026, 11, 10, 5, tzinfo=UTC)
END = START + timedelta(days=1)
OTHER = "someone-else"


def _role(n: int, status: str, owner: str = OWNER, **more) -> Opportunity:
    return Opportunity(owner=owner, slug=f"fn-{owner}-{n}", company=f"Company {n}", title=f"Role Title {n}",
                       status=status, fit=3, match_key=f"company {n}|role title {n}|{owner}", origin="scout",
                       created_at=START - timedelta(days=30), **more)


async def _run(moves, roles) -> dict | None:
    """`roles` by number; `moves` as (number, from, to, at, owner)."""
    async with db.session_factory()() as session:
        # The insert hook records a move for each new role; stamp those long before the day so only `moves` count.
        session.info[STAGE_MOVES_AT] = START - timedelta(days=400)
        rows = {n: r for n, r in roles.items()}
        session.add_all(rows.values())
        await session.flush()
        session.add_all(StageMove(owner=o, role_id=rows[n].id, from_status=f, to_status=t, at=at)
                        for n, f, t, at, o in moves)
        await session.commit()
    async with db.session_factory()() as session:
        got = await funnel.section(session, OWNER, DAY, START, END)
    return None if got is None else got.door


async def test_a_day_with_no_moves_says_nothing(js):
    assert await _run([], {1: _role(1, stages.FIRST_IMPRESSION)}) is None


async def test_entries_exits_and_days_in_a_stage_are_counted_for_the_day(js):
    t = START + timedelta(hours=2)
    roles = {n: _role(n, stages.SECOND_IMPRESSION) for n in (1, 2, 3, 4)}
    moves = [
        (1, None, "first_impression", t - timedelta(days=6), OWNER),
        (1, "first_impression", "second_impression", t, OWNER),                    # 6 days in First Impression
        (2, None, "first_impression", t - timedelta(days=2), OWNER),
        (2, "first_impression", "second_impression", t, OWNER),                    # 2 days
        (3, None, "first_impression", t - timedelta(days=4), OWNER),
        (3, "first_impression", "second_impression", t, OWNER),                    # 4 days: median 4
        (4, None, "first_impression", t, OWNER),                                   # found today
        (4, None, "first_impression", t, OTHER),                                   # someone else's line
        (1, "first_impression", "second_impression", START - timedelta(days=1), OTHER),
    ]
    got = await _run(moves, roles)
    assert got["entered"] == {"first_impression": 1, "second_impression": 3}
    assert got["left"] == {"first_impression": 3}
    assert got["median_days_in_stage"] == {"first_impression": 4.0}


async def test_a_role_last_moved_nine_days_ago_is_stalled_and_a_recent_one_is_not(js):
    t = START + timedelta(hours=1)
    roles = {1: _role(1, stages.FIRST_IMPRESSION), 2: _role(2, stages.FIRST_IMPRESSION),
             3: _role(3, stages.REJECTED), 4: _role(4, stages.READY_TO_LAUNCH)}
    moves = [
        (1, None, "first_impression", END - timedelta(days=9), OWNER),
        (2, None, "first_impression", END - timedelta(days=3), OWNER),
        (3, None, "first_impression", END - timedelta(days=20), OWNER),            # ended: not open, not stalled
        (4, "second_impression", "ready_to_launch", t, OWNER),
    ]
    got = await _run(moves, roles)
    assert got["stalled"] == {"first_impression": 1}


async def test_an_age_gate_closure_counts_as_lost_to_age_and_another_gate_does_not(js):
    t = START + timedelta(hours=1)
    roles = {1: _role(1, stages.GATED_OUT, screened_out_by="age"),
             2: _role(2, stages.GATED_OUT, screened_out_by="location"),
             3: _role(3, stages.GATED_OUT, screened_out_by="age")}
    moves = [(1, "first_impression", "gated_out", t, OWNER), (2, "first_impression", "gated_out", t, OWNER),
             (3, "first_impression", "gated_out", START - timedelta(days=2), OWNER)]
    got = await _run(moves, roles)
    assert got["lost_to_age"] == 1


async def test_a_role_the_freshness_dial_stopped_counts_as_lost_to_age(js):
    """Found 2026-12-08 (bug hunt 5): the dial's stop is stored with the gate RULE, so the figure read 0 every night
    while the age pass closed hundreds a day."""
    from tests.jobsearch.test_age_out import GATES
    from tests.support import load_profile

    async with db.session_factory()() as session:
        await load_profile(session, OWNER, gates=GATES)
        await session.commit()
    t = START + timedelta(hours=1)
    roles = {1: _role(1, stages.GATED_OUT, screened_out_by="rule", screened_out_gate_id="dial-freshness-must"),
             2: _role(2, stages.GATED_OUT, screened_out_by="rule", screened_out_gate_id="some-other-rule"),
             3: _role(3, stages.GATED_OUT, screened_out_by="location")}
    moves = [(n, "first_impression", "gated_out", t, OWNER) for n in (1, 2, 3)]
    got = await _run(moves, roles)
    assert got["lost_to_age"] == 1


async def test_converted_counts_what_was_kept_and_reached_each_ranked_stage(js):
    t = START + timedelta(hours=1)
    roles = {n: _role(n, stages.APPLIED) for n in range(1, 6)}
    moves = [(1, None, "landing_zone", t, OWNER), (2, None, "gated_out", t, OWNER),
             (3, "second_impression", "ready_to_launch", t, OWNER), (4, "ready_to_launch", "applied", t, OWNER),
             (5, "first_impression", "second_impression", t, OWNER)]
    got = await _run(moves, roles)
    assert got["converted"] == {"kept": 1, "first_impression": 0, "second_impression": 1, "ready": 1, "applied": 1}


async def test_a_day_that_moved_more_roles_than_a_statement_may_hold_arguments_for_is_still_counted(js):
    """Deep review 2, item 67: the look at the earlier moves and at the roles lost to the age gate bound one argument
    for each moved role, so a day that moved over 32,766 roles failed ("too many SQL variables"). The moves here are
    made in memory (none of the roles is stored: the look finds nothing for them, and must still run)."""
    import uuid

    ids = [uuid.uuid4() for _ in range(40_000)]
    moves = [StageMove(owner=OWNER, role_id=i, from_status="first_impression", to_status="second_impression",
                       at=START + timedelta(hours=1)) for i in ids]
    async with db.read_session_factory()() as reader:
        assert await funnel._days_in_stage(reader, OWNER, moves) == {}
        assert await funnel._lost_to_age(reader, OWNER, set(ids)) == 0


async def _stalled_as_it_was(session, owner, end) -> dict[str, int]:
    """The look before the 2026-12-10 rewrite, kept here as the reference the new one must equal: the newest move of
    every role the owner has, joined to the open roles."""
    from sqlalchemy import func, select

    last = (select(StageMove.role_id, func.max(StageMove.at).label("at")).where(StageMove.owner == owner)
            .group_by(StageMove.role_id).subquery())
    rows = await session.execute(
        select(Opportunity.status, func.count()).join(last, last.c.role_id == Opportunity.id).where(
            Opportunity.owner == owner, Opportunity.status.in_(stages.OPEN),
            last.c.at < END - timedelta(days=funnel.STALLED_DAYS)).group_by(Opportunity.status))
    return {status: int(n) for status, n in rows}


async def test_the_stalled_count_equals_the_older_look_on_every_kind_of_role(js):
    """Same answer as before the rewrite: a role with only its first move, a move exactly at the cutoff, one move
    recent and one old, a move of another owner's line, an ended role, a role of another owner."""
    cut = END - timedelta(days=funnel.STALLED_DAYS)
    roles = {1: _role(1, stages.FIRST_IMPRESSION), 2: _role(2, stages.FIRST_IMPRESSION), 3: _role(3, stages.APPLIED),
             4: _role(4, stages.APPLIED), 5: _role(5, stages.READY_TO_LAUNCH), 6: _role(6, stages.REJECTED),
             7: _role(7, stages.LANDING_ZONE), 8: _role(8, stages.LANDING_ZONE),
             9: _role(9, stages.FIRST_IMPRESSION, owner=OTHER)}
    moves = [
        (1, None, "first_impression", cut - timedelta(minutes=1), OWNER),          # just over: stalled
        (2, None, "first_impression", cut, OWNER),                                 # exactly at the cutoff: not stalled
        (3, None, "applied", cut - timedelta(days=3), OWNER),
        (3, "applied", "applied", END - timedelta(days=1), OWNER),                 # an old move and a recent one: not
        (4, None, "applied", cut - timedelta(days=30), OWNER),
        (4, None, "applied", END + timedelta(days=1), OWNER),                      # after the window's end: not stalled
        (6, None, "first_impression", cut - timedelta(days=9), OWNER),             # ended: not open
        (7, None, "landing_zone", cut - timedelta(days=5), OTHER),                 # another line's move
        (9, None, "first_impression", cut - timedelta(days=9), OTHER),
    ]
    # Each new role also has the move the insert hook stamps 400 days back: 5, 7 and 8 stall on it.
    await _run(moves, roles)
    async with db.read_session_factory()() as session:
        now = await funnel._stalled(session, OWNER, END)
        before = await _stalled_as_it_was(session, OWNER, END)
    assert now == before == {"first_impression": 1, "landing_zone": 2, "ready_to_launch": 1}


async def test_the_stalled_look_probes_each_open_role_s_moves_and_scans_no_table(js):
    """The older look grouped every move of the owner (1.7 s on the live data, over 300,000 moves); the new one is
    answered by the moves index one open role at a time."""
    from sqlalchemy import text

    await _run([(1, None, "first_impression", START - timedelta(days=20), OWNER)],
               {1: _role(1, stages.FIRST_IMPRESSION)})
    async with db.read_session_factory()() as session:
        stmt = funnel._stalled_statement(OWNER, END).compile(compile_kwargs={"literal_binds": True})
        plan = " ".join(str(r[3]) for r in await session.execute(text("EXPLAIN QUERY PLAN " + str(stmt))))
    assert "SCAN js_stage_moves" not in plan and "ix_js_stage_moves_role_at" in plan
