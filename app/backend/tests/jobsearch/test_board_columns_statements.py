"""The board reads every lane's cards and facts once, not once for each lane.

`columns` read the cards and the facts of a lane's page, then the next lane's, and so on: 83 to 102 awaits for a board.
It now plans first (each lane's count and ids), then reads the cards and the facts of all the pages together. The
answer is the same. Every name here is made up."""



from sqlalchemy import select

from app import db
from app.jobsearch import stages
from app.jobsearch.models import Opportunity
from app.jobsearch.pipeline import board, stored_order
from app.jobsearch.pipeline import row as role_row
from app.models.work import TrailEvent
from app.timeutil import utc_now
from tests.builders import GATE_ZERO, counted, rank_roles
from tests.jobsearch.test_board_loads import statements
from tests.jobsearch.test_role_row import _role
from tests.support import OWNER, load_profile


async def _world() -> None:
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        now = utc_now()
        roles = [_role(f"{status}-{n}", status, **(counted() if status == stages.SECOND_IMPRESSION else {}))
                 for status in [s for _, ss in stages.LANES for s in ss] for n in range(2)]
        session.add_all(roles)
        await session.flush()
        first = [r for r in roles if r.status == stages.FIRST_IMPRESSION]
        await rank_roles(session, {first[0].id: GATE_ZERO, first[1].id: 70})
        # a role the owner moved by hand: a gate zero that stays readable
        ready = next(r for r in roles if r.status == stages.READY_TO_LAUNCH)
        await rank_roles(session, {ready.id: GATE_ZERO})
        session.add(TrailEvent(owner=OWNER, actor="person", who="You", event="role_moved", sentence="You moved it.",
                               link_kind="opportunity", link_id=ready.id, at=now))
        await stored_order.settle(session, OWNER)
        await session.commit()


async def _per_lane(session) -> list[dict]:
    """The old composition, one lane after another, kept as the reference."""
    facts = await role_row._owner_facts(session, OWNER)
    out = []
    for lane, statuses in stages.LANES:
        limit = role_row._shown(lane)
        count, ids = await role_row._lane_ids(session, OWNER, facts, lane, statuses, limit, 0, None, None)
        cards = await role_row._cards(session, ids)
        shown = [cards[i] for i in ids if i in cards]
        page = await role_row._page_facts(session, OWNER, facts, shown)
        out.append({"key": lane, "label": board.STAGE_LABELS[lane], "count": count,
                    "cards": [role_row._shape(r, page) for r in shown]})
    return out


async def test_the_board_reads_every_lane_once_and_says_what_each_lane_said(js):
    await _world()
    async with db.session_factory()() as session:
        reference = await _per_lane(session)
        await session.rollback()
    async with db.session_factory()() as session:
        with statements() as seen:
            columns = await role_row.columns(session, OWNER)
        await session.rollback()
    lanes = [c for c in columns if c["key"] != board.ADDED_LINKS]
    assert sum(1 for c in lanes if c["cards"]) >= 5
    assert lanes == reference
    # Old: 35. New: 50 (docs/PRD.md 24.15b, 24.18): the roles above the bar get the deck's one reason on their cards,
    # one ledger read (`row._challenges`) of 15 statements for the whole board, not one for each lane.
    # 3.1.3: 51. The profile in force is looked at on a reader while the session is free (CLAUDE.md "The writer's turn
    # is for writing"; docs/spec/backlog/performance-plan.md item 1C): its reader's BEGIN is one more statement, and the
    # writer's turn begins later.
    assert len(seen) <= 51, chr(10).join(q[:110] for q in seen)


async def test_a_paged_lane_still_says_its_page(js):
    await _world()
    async with db.session_factory()() as session:
        got = await role_row.columns(session, OWNER, stages.FIRST_IMPRESSION, page=1, size=1)
        await session.rollback()
    assert len(got) == 1 and len(got[0]["cards"]) == 1 and got[0]["page"] == 1 and got[0]["pages"] == 2


async def _old_asks(session, ids) -> dict:
    """A test-local copy of the ask read as `row._asks` makes it: a statement of its own, the id and the integer."""
    ask = Opportunity.analysis["ask"]["ask"].as_integer()
    found = await session.execute(select(Opportunity.id, ask).where(Opportunity.id.in_(ids)))
    return {i: a for i, a in found if a is not None}


async def test_the_board_reads_the_asks_with_the_cards_and_says_what_it_said(js):
    await _world()
    async with db.session_factory()() as session:
        roles = list((await session.scalars(select(Opportunity).order_by(Opportunity.slug))).all())
        for n, role in enumerate(roles):
            if n % 3 != 2:  # two in three have research, the others none
                role.analysis = {"ask": {"ask": 90000 + n * 1000}}
        await session.commit()
    async with db.session_factory()() as session:
        reference = await _per_lane(session)
        every = [r.id for r in (await session.scalars(select(Opportunity))).all()]
        old = await _old_asks(session, every)
        assert len(old) >= 5 and len(old) < len(every)
        await session.rollback()
    async with db.session_factory()() as session:
        with statements() as seen:
            columns = await role_row.columns(session, OWNER)
        await session.rollback()
    lanes = [c for c in columns if c["key"] != board.ADDED_LINKS]
    assert lanes == reference
    assert sum(1 for c in lanes for card in c["cards"] if card["ask"]) >= 5
    # Old: 42. New: 57, the same 15 statements of the one ledger read (docs/PRD.md 24.15b, 24.18).
    # 3.1.3: 61. The profile in force is looked at on a reader while the session is free (performance-plan item 1C):
    # its two looks add two readers' BEGINs, and with the writer's turn not yet begun two later looks go to readers too.
    # 3.5.5: 60. A page that holds a challenger reads where its roles stand once (the read roles the gap holds share
    # the unread ones' reading) and the bar with the challengers, one statement fewer (docs/PRD.md 24.15b).
    assert len(seen) == 60, chr(10).join(q[:110] for q in seen)
    heads = [q.split(" FROM ")[0] for q in seen if " FROM js_opportunities" in q]
    ask_only = [h for h in heads if h.startswith("SELECT js_opportunities.id, ") and "CAST(JSON_EXTRACT(" in h
                and "js_opportunities.company" not in h]
    assert not ask_only, ask_only


def _gap_reads(seen: list[str]) -> list[str]:
    """The statements that count the employers applied to (`go_checks._gap`): a row for each role in an applied
    stage with its newest Applied and Active Discussion moves. Since 2A a read is two statements (the roles in an
    applied stage, and the roles outside one that have an application move, each through its own index); a read is
    counted by its first."""
    return [q for q in seen if q.startswith("SELECT js_opportunities.company, js_opportunities.employer_id, ")
            and "js_stage_moves" in q and "status NOT IN" not in q]


async def _gap_world() -> None:
    from app.jobsearch.missions import numbers as mission_numbers

    await _world()
    async with db.session_factory()() as session:
        await mission_numbers.save(session, OWNER, {"days_between_employer_applications": 14}, by="owner")
        session.add_all([_role(f"applied-acme-{n}", stages.APPLIED, company="Acme") for n in range(2)])
        await session.flush()
        await stored_order.settle(session, OWNER)
        await session.commit()


async def test_the_employer_gap_is_read_once_for_a_call_that_holds_it_shared_and_each_time_otherwise(js):
    """Found 2026-12-10 (page SQL speed): the board's challenger ledger, its gap-held reads and the day each gap ends
    each asked for the employers applied to (a read of every Applied move, 0.5 to 1.1 s on the live data), twice a
    board. Under `gap_shared` the call reads it once and every ask gets the same answer; outside it each ask reads."""
    from app.jobsearch.browser import go_checks

    await _gap_world()
    today = role_row.owner_today()

    async def asks(session):
        return await go_checks.gapped_employers(session, OWNER, today), await go_checks.gap_ends(session, OWNER, today)

    async with db.session_factory()() as session:
        with statements() as seen:
            alone = [await asks(session), await asks(session)]
        await session.rollback()
    assert len(_gap_reads(seen)) == 4, "each ask reads it"
    async with db.session_factory()() as session:
        with statements() as seen, go_checks.gap_shared():
            shared = [await asks(session), await asks(session)]
        await session.rollback()
    assert len(_gap_reads(seen)) == 1, chr(10).join(q[:110] for q in seen)
    assert shared == alone and alone[0][0] == {go_checks.gap_key(_role("x", "applied", company="Acme"))}
    async with db.session_factory()() as session:
        with statements() as seen:
            await asks(session)
        await session.rollback()
    assert len(_gap_reads(seen)) == 2, "nothing is kept past the call"


async def test_the_board_counts_the_employer_gap_once_for_the_whole_call_and_says_what_it_said(js):
    await _gap_world()
    async with db.session_factory()() as session:
        reference = await _per_lane(session)
        await session.rollback()
    async with db.session_factory()() as session:
        with statements() as seen:
            columns = await role_row.columns(session, OWNER)
        await session.rollback()
    assert [c for c in columns if c["key"] != board.ADDED_LINKS] == reference
    assert len(_gap_reads(seen)) <= 1, chr(10).join(q[:110] for q in seen)


async def test_a_role_page_reads_the_job_board_hosts_once_and_says_what_it_said(js):
    """Found 2026-12-10 (page SQL speed): the role's page asked for the owner's job board hosts for its top row and
    again for its two links; the hosts are read once for the page. The row alone says the same with or without them."""
    from app.jobsearch.pipeline import page as role_page

    await _world()
    async with db.session_factory()() as session:
        role = (await session.scalars(
            select(Opportunity).where(Opportunity.status == stages.SECOND_IMPRESSION))).first()
        assert role is not None
        role_id = role.id
        alone = await role_row.row(session, OWNER, role_id)
        from app.jobsearch.employers import follow as employer_posting

        boards = await employer_posting.job_board_hosts(session, OWNER)
        shared = await role_row.row(session, OWNER, role_id, boards=boards)
        await session.rollback()
    assert alone == shared
    async with db.session_factory()() as session:
        with statements() as seen:
            await role_page.detail(session, OWNER, role_id)
        await session.rollback()
    hosts = [q for q in seen if "json_group_array(json_array(js_sites.url, js_sites.kind))" in q]
    assert len(hosts) == 1, chr(10).join(q[:110] for q in seen)
