"""A Followup needed role the queue would reach only after the freshness limit is not chased (the owner, 2026-12-03:
"yes"; docs/PRD.md 32.6): `chase.reachable` is the pure rule, and the browser queue leaves such a role without an item,
stays Followup needed with its reason, and chases it again once the queue is shorter. The rate is what the read group
settled in the last days; with none, nothing is skipped. Every name here is made up and no test reaches the network."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app import db
from app.jobsearch import stages
from app.jobsearch.browser import pace as bp
from app.jobsearch.browser import queue as bq
from app.jobsearch.models import BrowserAttempt, BrowserItem, Opportunity
from app.jobsearch.postings import chase
from app.jobsearch.postings import followup_audit as audit
from app.jobsearch.profile.gates import Gate
from tests.builders import ONE, browser_world, in_session, items
from tests.jobsearch.example_world import example_world  # noqa: F401  (the fixture)
from tests.jobsearch.test_browser_work import FRESH_PASS, WORKER, _days_ago, _hard_pass, _role
from tests.support import DEFAULT_OWNER as OWNER

pytestmark = pytest.mark.usefixtures("example_world")

NOW = datetime.now(UTC)  # one reading of the clock for the module; ages are counted from the owner's today


def must(value=15) -> Gate:
    return Gate(id="must-freshness", kind="job_fact", section="posting", fact="posted_days", op="<=", value=value)


# --- the pure rule -----------------------------------------------------------------------------------------------


def test_a_role_two_days_from_the_limit_behind_100_items_at_10_a_day_is_not_reachable():
    assert chase.reachable([must()], 13, 0, 100, 10) is False, "ten days in the queue take it to 23 days"


def test_the_same_role_with_five_items_ahead_is_reachable():
    assert chase.reachable([must()], 13, 0, 5, 10) is True, "one day in the queue: 14 days"


def test_with_no_rate_every_role_is_reachable_whatever_is_ahead():
    assert chase.reachable([must()], 14, 0, 10_000, None) is True
    assert chase.reachable([must()], 14, 0, 10_000, 0) is True


def test_the_chase_margin_is_kept_on_top_of_the_wait():
    assert chase.reachable([must()], 10, 3, 20, 10) is True, "10 + 2 days waiting + 3 margin is 15"
    assert chase.reachable([must()], 11, 3, 20, 10) is False


def test_with_nothing_ahead_it_is_the_chases_own_rule():
    assert chase.reachable([must()], 12, 3, 0, 5) is chase.fresh_after([must()], 12, 3)


def test_no_freshness_line_or_unknown_age_is_reachable():
    assert chase.reachable([], 400, 3, 1000, 1) is True
    assert chase.reachable([must()], None, 3, 1000, 1) is True


# --- the queue ---------------------------------------------------------------------------------------------------

FOUR_AHEAD = (1, 2, 3, 4)  # ages of the young roles that go before the old one (the youngest first)


async def _world(*, history: bool = True) -> dict[str, uuid.UUID]:
    """A pass of 15 days with no margin, four young roles and one 12 days old, all Followup needed on the one board,
    and, with `history`, one item of the board settled yesterday: a rate of one a day. The old role has four items
    ahead of it: 12 + 4 = 16 days, over the limit."""
    await browser_world()
    await _hard_pass(FRESH_PASS, chase_fresh_days=0)
    made: dict[str, uuid.UUID] = {}
    for n, age in enumerate(FOUR_AHEAD, 1):
        made[f"young{n}"] = await _role(n, status="followup_needed", posted=_days_ago(age))
    made["old"] = await _role(9, status="followup_needed", posted=_days_ago(12))
    if history:
        async with db.session_factory()() as session:
            item = BrowserItem(id=uuid.uuid4(), owner=OWNER, kind=bp.SOURCE, target="settled-before", state="done",
                               link=f"https://www.{ONE}/jobs/settled", domain="example.test", tries=1,
                               next_at=NOW, priority=2,
                               code_only=True, created_at=NOW)
            session.add(item)
            await session.flush()
            session.add(BrowserAttempt(owner=OWNER, item_id=item.id, kind=bp.SOURCE, at=NOW - timedelta(days=1),
                                       outcome="found"))
            await session.commit()
    return made


async def _refresh() -> None:
    await in_session(WORKER, lambda s: bq.refresh(s, OWNER, NOW))


async def _queued() -> set[str]:
    return {row.target for row in await items() if row.state == "waiting"}


async def _note_of(role_id: uuid.UUID) -> tuple[str | None, str]:
    async with db.session_factory()() as session:
        role = await session.get(Opportunity, role_id)
        return role.browser_note, role.status


async def test_a_role_that_would_pass_the_limit_before_its_turn_is_not_queued_and_says_why(js):
    made = await _world()
    await _refresh()
    queued = await _queued()
    assert str(made["old"]) not in queued, "four items ahead at one a day: over the limit before its turn"
    assert {str(made[f"young{n}"]) for n in (1, 2, 3, 4)} <= queued
    assert await _note_of(made["old"]) == (chase.AGING_NOTE, stages.FOLLOWUP_NEEDED), "kept, with its reason"


async def test_with_no_rate_known_the_same_role_is_queued(js):
    made = await _world(history=False)
    await _refresh()
    assert str(made["old"]) in await _queued()
    assert (await _note_of(made["old"]))[0] is None


async def test_when_the_queue_shortens_the_role_is_queued_again_and_loses_the_note(js):
    made = await _world()
    await _refresh()
    async with db.session_factory()() as session:  # one young role leaves Followup needed: three are ahead now
        (await session.get(Opportunity, made["young4"])).status = stages.GONE_QUIET
        await session.commit()
    await _refresh()
    assert str(made["old"]) in await _queued()
    assert (await _note_of(made["old"]))[0] is None


async def test_a_role_read_first_is_exempt(js):
    made = await _world()
    async with db.session_factory()() as session:
        (await session.get(Opportunity, made["old"])).favorited_at = NOW
        await session.commit()
    await _refresh()
    assert str(made["old"]) in await _queued(), "a starred role is the owner's, never code-only"


async def test_a_role_with_a_note_of_its_own_keeps_it(js):
    made = await _world()
    async with db.session_factory()() as session:
        (await session.get(Opportunity, made["old"])).browser_note = "a worker's own note"
        await session.commit()
    await _refresh()
    assert (await _note_of(made["old"]))[0] == "a worker's own note"
    assert str(made["old"]) not in await _queued()


async def test_an_attempt_whose_lease_ran_out_is_no_rate(js):
    made = await _world()
    async with db.session_factory()() as session:
        for attempt in (await session.scalars(select(BrowserAttempt))).all():
            attempt.outcome = bp.NO_RESULT
        await session.commit()
    await _refresh()
    assert str(made["old"]) in await _queued(), "nothing settled: the rate is unknown"


# --- the count ---------------------------------------------------------------------------------------------------


async def test_the_audit_counts_the_roles_the_queue_would_leave(js):
    made = await _world()
    async with db.session_factory()() as session:
        got = await audit.count(session, OWNER)
    assert got["will_age_out_before_reached"] == {"roles": 1, "ids": [str(made["old"])]}
    assert got["still_chaseable"]["roles"] == 5


async def test_the_audit_counts_none_when_no_group_has_a_rate(js):
    await _world(history=False)
    async with db.session_factory()() as session:
        got = await audit.count(session, OWNER)
    assert got["will_age_out_before_reached"] == {"roles": 0, "ids": []}


async def test_the_aging_notes_are_looked_up_before_the_turn_and_the_turn_only_writes(js):
    """Found 2026-12-10: the lookup of the roles that hold the aging note ran under the writer's turn (a scan of every
    role's note, 76 to 96 seconds once the table was large). It is read with the plan, on a reader, and the turn covers
    only the write."""
    from sqlalchemy import event

    made = await _world()
    in_turn: list[bool] = []
    under_turn: list[str] = []
    ended: list[bool] = []

    def asked(_waited: float) -> None:
        in_turn.append(True)

    def over(_waited: float, _held: float | None) -> None:
        ended.append(True)
        in_turn.clear()

    def seen(_conn, _cursor, statement, *_):
        said = " ".join(statement.split()).lower()
        if in_turn and said.startswith("select") and "from js_opportunities" in said and "browser_note" in said:
            under_turn.append(said[:120])

    sync_engine = db.engine().sync_engine
    db.turn_watchers.append(asked)
    db.turn_ends.append(over)
    event.listen(sync_engine, "before_cursor_execute", seen)
    try:
        await _refresh()
    finally:
        event.remove(sync_engine, "before_cursor_execute", seen)
        db.turn_watchers.remove(asked)
        db.turn_ends.remove(over)
    assert ended, "the refresh wrote, so it took a turn"
    assert under_turn == [], f"the notes were read under the writer's turn: {under_turn}"
    assert (await _note_of(made["old"]))[0] == chase.AGING_NOTE, "the write still happened"


async def test_a_refresh_with_nothing_new_takes_no_writers_turn(js):
    """Found 2026-12-10 (dispatcher-pass measurement of the same kind): under load every statement under the writer's
    turn costs many slow loop hops, and a refresh that found nothing to change still took the turn at the queue's
    trailing reads (the stops' look, the scope's look, the noise sweep). Each looks on a reader and takes the turn
    only when it has something to write; a second refresh over the same roles changes nothing and takes none."""
    await _world()
    await _refresh()  # the first one writes the items and the notes
    asked: list[float] = []
    db.turn_watchers.append(asked.append)
    try:
        await _refresh()
    finally:
        db.turn_watchers.remove(asked.append)
    assert asked == [], "nothing changed, so nothing was written and no turn was asked for"
