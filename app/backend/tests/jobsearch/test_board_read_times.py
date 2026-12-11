"""A board read at the times its runbook names (`read_times`; the owner, 2026-11-19: a site is stopped for good only at
its second refusal, and the followed board is read at 01:00 and 13:00 with its page reads running until its queue is
empty). Three things are pinned: when the schedule starts the board-only read (`missions.part_due`, the Read mission),
which items the board's queue hands out at midday (`takeable.board_page_read`) and that nothing else of the backlog
does. Every site here is made up (`.test`)."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app import db
from app.jobsearch.browser import pace as bp
from app.jobsearch.browser import takeable
from app.jobsearch.browser.takeable import Taker
from app.jobsearch.missions import boards_night, start_offset
from app.jobsearch.missions import core as missions
from app.jobsearch.models import BrowserItem, Mission, MissionRun
from app.jobsearch.work import hours as night
from app.sites import registry
from app.sites.registry import Registry
from app.sites.schema import Runbook
from tests.support import DEFAULT_OWNER as OWNER
from tests.support import load_profile, pin_clock

BOARD = "timedboard.test"  # a followed board whose runbook names its times
OTHER = "otherboard.test"  # a board that names none
DAY = datetime(2026, 11, 19, 13, 5, tzinfo=UTC)  # after 13:00, outside the off hours (01:00 to 07:00)


@pytest.fixture
def times(monkeypatch):
    monkeypatch.setattr(start_offset, "draw", lambda: 0)  # the start offset has its own tests below
    docs = [{"schema": 1, "key": "timed", "name": "Timed", "kind": "board", "hosts": [BOARD], "pace_seconds": 30.0,
             "stop": "until_next_off_hours", "follow_to_employer": True, "read_times": ["01:00", "13:00"]},
            {"schema": 1, "key": "other", "name": "Other", "kind": "board", "hosts": [OTHER]}]
    with registry.replaced(Registry([Runbook.model_validate(d) for d in docs], restricted_present=True,
                                    terms=())) as reg:
        yield reg


def _item(key: str, *, kind: str = bp.LISTING, domain: str = BOARD, priority: int = bp.BACKLOG,
          state: str = "waiting") -> BrowserItem:
    return BrowserItem(
        id=uuid.uuid5(uuid.NAMESPACE_URL, key), owner=OWNER, kind=kind, target=key,
        link=f"https://www.{domain}/j/{key}", domain=domain, state=state, tries=0, next_at=DAY, priority=priority,
        order_at=DAY, code_at=None, code_only=False, created_at=DAY)


async def _offered(at: datetime = DAY) -> list[str]:
    async with db.session_factory()() as session:
        return [row.target for row, _ in await takeable.ask(session, Taker.code(OWNER), at)]


def _by_day(monkeypatch, reading: bool = False, boards: bool = True) -> None:
    """The browser's grid reads an unticked hour; the boards' grid a ticked one (`boards`)."""
    monkeypatch.setattr(night, "in_ticked", lambda s, mission, now=None: boards and mission == takeable.BOARD_MISSION)
    monkeypatch.setattr(takeable, "feed_reading", lambda: reading)


# --- the page reads -------------------------------------------------------------------------------------------------


async def test_the_boards_page_reads_are_taken_in_the_boards_ticked_hours_and_no_other_backlog(js, times, monkeypatch):
    _by_day(monkeypatch)
    async with db.session_factory()() as session:
        session.add_all([_item("page-read"), _item("another-page", domain=OTHER),
                         _item("source", kind=bp.SOURCE), _item("read", kind=bp.READ),
                         _item("other-read", kind=bp.READ, domain=OTHER)])
        await session.commit()
    assert await _offered() == ["page-read"], (
        "a `listing` item of the board whose runbook names times, and nothing else of the backlog: not a listing of a "
        "board that names none, not the board's own source or read")


async def test_the_page_reads_wait_for_a_ticked_hour_of_the_boards_grid(js, times, monkeypatch):
    """A time in an unticked hour of Read the employers' boards waits for the next ticked one (PRD 25.10)."""
    _by_day(monkeypatch, boards=False)
    async with db.session_factory()() as session:
        session.add(_item("page-read"))
        await session.commit()
        waiting = await takeable.backlog(session, OWNER, bp.WORKER, DAY)
    assert await _offered() == [], "no hour of the boards' grid is ticked: nothing is asked of the board"
    assert waiting.count == 0
    _by_day(monkeypatch, boards=True)
    assert await _offered() == ["page-read"], "and the ticked hour lets it go"


async def test_the_page_reads_wait_while_the_boards_search_is_read_and_go_when_it_ends(js, times, monkeypatch):
    async with db.session_factory()() as session:
        session.add(_item("page-read"))
        await session.commit()
    _by_day(monkeypatch, reading=True)
    assert await _offered() == [], "while the board's search is read its page reads wait for it (`held_for_feed`)"
    _by_day(monkeypatch, reading=False)
    assert await _offered() == ["page-read"], "and the read's end lets them go"


async def test_the_page_reads_stop_when_the_boards_queue_is_empty(js, times, monkeypatch):
    _by_day(monkeypatch)
    async with db.session_factory()() as session:
        session.add_all([_item("one"), _item("two"), _item("another", domain=OTHER, kind=bp.READ)])
        await session.commit()
    assert sorted(await _offered()) == ["one", "two"]
    async with db.session_factory()() as session:
        for row in (await session.scalars(select(BrowserItem).where(BrowserItem.domain == BOARD))).all():
            row.state = "done"
        await session.commit()
    assert await _offered() == [], "nothing is asked of the board once its queue is empty; the other domain's item " \
        "is still the backlog's and waits for the off hours"


async def test_a_sessions_stall_count_is_as_it_was_for_the_page_reads_are_the_apps_code_alone(js, times, monkeypatch):
    """No session takes a `listing` item (`pace.WORK`), so the board's page reads are no work waiting for a session: by
    day the count is the owner's items alone, as before."""
    _by_day(monkeypatch)
    async with db.session_factory()() as session:
        session.add_all([_item("page-read"), _item("source", kind=bp.SOURCE),
                         _item("read", kind=bp.READ, domain=OTHER), _item("asked", kind=bp.READ, priority=0)])
        await session.commit()
        got = await takeable.backlog(session, OWNER, bp.WORKER, DAY)
    assert got.count == 1


async def test_the_sql_twin_keeps_every_row_the_row_rule_keeps(js, times):
    rows = [_item(f"{kind}-{priority}-{domain}", kind=kind, priority=priority, domain=domain)
            for kind in (bp.SOURCE, bp.READ, bp.SCAN, bp.MAP, bp.RECORD, bp.LISTING)
            for priority in (0, bp.BACKLOG) for domain in (BOARD, OTHER)]
    async with db.session_factory()() as session:
        session.add_all(rows)
        await session.commit()
        stored = list((await session.scalars(select(BrowserItem))).all())
        kept = set((await session.scalars(select(BrowserItem.target).where(takeable.taken_any_hours()))).all())
        read = set((await session.scalars(select(BrowserItem.target).where(takeable.board_page_reads()))).all())
    assert {r.target for r in stored if takeable.taken_any_hour(r)} == kept
    assert {r.target for r in stored if takeable.board_page_read(r)} == read == {
        f"{bp.LISTING}-{p}-{BOARD}" for p in (0, bp.BACKLOG)}


# --- the start at the board's second time ---------------------------------------------------------------------------


async def _read_mission(session, *, ran_at: datetime | None) -> Mission:
    await load_profile(session, OWNER)
    await missions.ensure(session, OWNER)
    mission = await missions.get(session, OWNER, missions.READ)
    mission.state = "on"
    if ran_at is not None:
        session.add(MissionRun(owner=OWNER, mission_id=mission.id, started_by="schedule", started_at=ran_at,
                               ended_at=ran_at, outcome="done", summary="", started={}))
    await session.commit()
    return mission


@pytest.mark.parametrize(("now", "part"), [
    (datetime(2026, 11, 19, 12, 59, tzinfo=UTC), None),
    (datetime(2026, 11, 19, 13, 0, tzinfo=UTC), "board"),
    (datetime(2026, 11, 19, 20, 0, tzinfo=UTC), "board")])
async def test_the_board_part_is_due_from_its_time_once_the_nights_read_has_run(js, times, now, part):
    async with db.session_factory()() as session:
        mission = await _read_mission(session, ran_at=datetime(2026, 11, 19, 1, 0, tzinfo=UTC))
        assert await missions.part_due(session, mission, now) == part


async def test_the_board_part_is_not_due_after_it_ran_nor_for_a_paused_or_on_demand_mission(js, times):
    async with db.session_factory()() as session:
        mission = await _read_mission(session, ran_at=datetime(2026, 11, 19, 13, 1, tzinfo=UTC))
        at = datetime(2026, 11, 19, 20, 0, tzinfo=UTC)
        assert await missions.part_due(session, mission, at) is None, "it ran at 13:01: the next time is 01:00"
        later = datetime(2026, 11, 20, 1, 0, tzinfo=UTC)
        assert await missions.part_due(session, mission, later) == "board", "01:00 is the mission's own time too"
        mission.state = "paused"
        assert await missions.part_due(session, mission, later) is None
        mission.state = "on"
        mission.schedule = {"kind": "on_demand"}
        assert await missions.part_due(session, mission, later) is None


async def test_a_board_that_names_no_time_adds_no_part(js):
    plain = Registry([Runbook.model_validate({"schema": 1, "key": "plain", "name": "Plain", "kind": "board",
                                              "hosts": [OTHER]})], terms=())
    with registry.replaced(plain):
        async with db.session_factory()() as session:
            mission = await _read_mission(session, ran_at=datetime(2026, 11, 19, 1, 0, tzinfo=UTC))
            assert await missions.part_due(session, mission, DAY) is None


async def test_the_schedule_starts_the_board_only_read_at_its_time_and_not_before(js, times, monkeypatch):
    started = []
    monkeypatch.setattr(boards_night, "start_in_background", lambda *a: started.append(a))
    async with db.session_factory()() as session:
        mission = await _read_mission(session, ran_at=datetime(2026, 11, 19, 1, 0, tzinfo=UTC))
        mission_id = mission.id
        early = datetime(2026, 11, 19, 12, 30, tzinfo=UTC)
        pin_clock(monkeypatch, early)
        await missions._tick(session, OWNER, mission, False, early)
        await session.commit()
        assert started == []
        assert await session.scalar(select(MissionRun).where(
            MissionRun.mission_id == mission_id, MissionRun.outcome == "running")) is None, "nothing before 13:00"
        pin_clock(monkeypatch, DAY)
        await missions._tick(session, OWNER, mission, False, DAY)
        await session.commit()
        run = await session.scalar(select(MissionRun).where(MissionRun.mission_id == mission_id,
                                                            MissionRun.outcome == "running"))
    assert run is not None and run.started_by == "schedule"
    assert run.started["board_only"] is True and run.started["details_per_night"] == 0
    assert len(started) == 1 and started[0][0] == run.id and started[0][2] == 0, "its own run is the one launched"


# --- the varied start -----------------------------------------------------------------------------------------------


async def test_the_board_part_starts_the_drawn_minutes_after_its_time_and_the_draw_is_kept(js, times, monkeypatch):
    draws = iter([25, 3])
    monkeypatch.setattr(start_offset, "draw", lambda: next(draws))
    async with db.session_factory()() as session:
        mission = await _read_mission(session, ran_at=datetime(2026, 11, 19, 1, 0, tzinfo=UTC))
        assert await missions.part_due(session, mission, datetime(2026, 11, 19, 12, 59, tzinfo=UTC)) is None
        assert await missions.part_due(session, mission, datetime(2026, 11, 19, 13, 24, tzinfo=UTC)) is None
        await session.commit()
        assert await missions.part_due(session, mission, datetime(2026, 11, 19, 13, 25, tzinfo=UTC)) == "board"
        # a restart asks again: the day's number is kept, not drawn a second time (the iterator's 3 stays unused)
        assert await missions.part_due(session, mission, datetime(2026, 11, 19, 13, 24, tzinfo=UTC)) is None


async def test_the_draw_is_one_per_day_and_time_and_stays_within_forty_minutes(js, monkeypatch):
    monkeypatch.setattr(start_offset.random, "randint", lambda low, high: high)
    thirteen = datetime(2026, 11, 19, 13, 0, tzinfo=UTC)
    async with db.session_factory()() as session:
        first = await start_offset.of(session, OWNER, thirteen)
        monkeypatch.setattr(start_offset.random, "randint", lambda low, high: low)
        assert await start_offset.of(session, OWNER, thirteen) == first, "kept"
        assert first.total_seconds() == 40 * 60
        assert await start_offset.of(session, OWNER, thirteen.replace(day=20)) == timedelta(0), "another day draws"
        assert await start_offset.of(session, OWNER, thirteen.replace(hour=1)) == timedelta(0), "another time draws"
