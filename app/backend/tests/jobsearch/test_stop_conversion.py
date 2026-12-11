"""The start settles what the per-host stop rule left (migration 0188 moved the stops themselves): the roles a host's
stop held, whose employer's board is not stopped, are read again; a job-system rest with no end gets one; a second run
changes nothing and an idle one takes no writer's turn (the owner, 2026-11-22: "we need to sort through all of this so
one block doesn't shut down the whole app."). Hosts are made up under `example.test`; no network."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from app import db
from app.jobsearch.browser import pace as bp
from app.jobsearch.fetch import host_stops
from app.jobsearch.models import BrowserDomain, BrowserItem, Opportunity
from tests.jobsearch.test_host_stops_board_scope import A_KEY, SHARED, A, B, shared  # noqa: F401  (fixture)
from tests.jobsearch.test_takeable import NOW, _ask, _item, _seed, _taker
from tests.support import DEFAULT_OWNER as OWNER

C = f"https://{SHARED}/board-c/jobs/303"
NOTE = f"{SHARED} is stopped: 403 at the board"
SYSTEM = "system:sharedsys"


async def _held(key: str, link: str, role: Opportunity | None, note: str = NOTE) -> BrowserItem:
    row = _item(key, kind=bp.READ, domain=host_stops.domain_of(SHARED), link=link, state=bp.STUCK)
    row.last_result, row.last_note, row.done_at = bp.BLOCKED, note, NOW
    row.role_id = role.id if role is not None else None
    return row


def _role(slug: str, note: str) -> Opportunity:
    return Opportunity(owner=OWNER, slug=slug, company="Globex", title="Programs Lead", origin="scout",
                       match_key=f"{slug}|programs lead", status="first_impression", browser_note=note,
                       created_at=NOW, found=NOW.date())


async def _world() -> None:
    roles = {k: _role(k, NOTE if k != "c" else f"The browser gave up after its tries: {NOTE}") for k in "abc"}
    async with db.session_factory()() as session:
        session.add_all(roles.values())
        await session.commit()
    await _seed(await _held("a", A, roles["a"]), await _held("b", B, roles["b"]), await _held("c", C, roles["c"]),
                domains=(BrowserDomain(owner=OWNER, domain=A_KEY, stopped_at=NOW - timedelta(days=1), refusals=2,
                                       stopped_for="403 at the board"),))


async def _settle(at: datetime | None = None) -> int:
    async with db.session_factory()() as session:
        changed = await host_stops.settle_old_stops(session, OWNER, at or NOW)
        await session.commit()
        return changed


async def _states() -> dict[str, tuple]:
    async with db.session_factory()() as session:
        items = {r.target: (r.state, r.last_note) for r in (await session.scalars(select(BrowserItem))).all()}
        notes = {r.slug: r.browser_note for r in (await session.scalars(select(Opportunity))).all()}
    return {k: (*items[k], notes[k]) for k in "abc"}


async def test_other_boards_held_items_wait_again_and_the_stopped_boards_stay_held(shared):  # noqa: F811
    await _world()
    async with db.session_factory()() as session:
        await host_stops.load(session, OWNER, NOW)
    assert await _settle() == 2
    got = await _states()
    assert got["a"] == (bp.STUCK, NOTE, NOTE)
    assert got["b"] == (bp.WAITING, None, None)
    assert got["c"] == (bp.WAITING, None, None), "the role's 'gave up after its tries' form of the note is cleared too"


async def test_a_second_run_changes_nothing(shared):  # noqa: F811
    await _world()
    assert await _settle() == 2
    before = await _states()
    assert await _settle() == 0
    assert await _states() == before


async def test_once_converted_the_other_boards_items_are_handed_out(shared):  # noqa: F811
    await _world()
    await _settle()
    async with db.session_factory()() as session:
        for row in (await session.scalars(select(BrowserItem).where(BrowserItem.state == bp.WAITING))).all():
            row.next_at = NOW
        await session.commit()
    assert sorted(await _ask(_taker())) == ["b", "c"]


async def test_a_job_system_rest_with_no_end_rests_to_the_next_off_hours(shared):  # noqa: F811
    await _seed(domains=(BrowserDomain(owner=OWNER, domain=SYSTEM, stopped_at=NOW - timedelta(days=2), refusals=2,
                                       stopped_for="too many requests"),
                         BrowserDomain(owner=OWNER, domain=f"{SYSTEM}2", stopped_at=NOW, refusals=0,
                                       stopped_until=NOW + timedelta(hours=3), stopped_for="rested")))
    assert await _settle() == 1
    async with db.session_factory()() as session:
        rows = {r.domain: r for r in (await session.scalars(select(BrowserDomain))).all()}
    mine = rows[SYSTEM]
    assert mine.stopped_until is not None and mine.stopped_until.replace(tzinfo=UTC) > NOW and mine.refusals == 0
    assert rows[f"{SYSTEM}2"].stopped_until.replace(tzinfo=UTC) == NOW + timedelta(hours=3), "one with a time is left"
    assert await _settle() == 0


async def test_with_nothing_to_settle_it_takes_no_writers_turn(shared):  # noqa: F811
    await _seed(_item("w", domain=host_stops.domain_of(SHARED), link=A))
    asked: list[float] = []
    db.turn_watchers.append(asked.append)
    try:
        assert await _settle() == 0
    finally:
        db.turn_watchers.remove(asked.append)
    assert asked == []
