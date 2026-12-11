"""Figure `backlog` (docs/PRD.md path 50.5, G6): per kind, what waits in the browser queue, its oldest age, what settles
an hour, the nights it would take to clear, and each day's closing backlog kept as history. Door only: no screen reads
it. Code-only items (the Follow up part of the queue) count under the Follow up grid, the rest under Read in your
browser's. Made-up items, fixed times, an injected clock."""

import uuid
from datetime import UTC, date, datetime, timedelta

import pytest

from app import db
from app.jobsearch.browser import pace as bp
from app.jobsearch.figures import backlog
from app.jobsearch.models import BrowserAttempt, BrowserItem
from app.jobsearch.pool import cost_report
from app.jobsearch.profile.schema import WEEKDAYS
from app.jobsearch.work import day_tally, scorecard
from tests.jobsearch.test_night_backup import WINDOW_PROFILE
from tests.support import OWNER, load_profile, save_settings

DAY = date(2026, 11, 19)
START, END = cost_report.window(DAY)
NOW = START + timedelta(days=1, hours=6)  # the next morning: the live read sees the day as over
AT = START + timedelta(hours=10)


@pytest.fixture(autouse=True)
def _clock(monkeypatch):
    day_tally.reset()
    monkeypatch.setattr(backlog, "utc_now", lambda: NOW)
    yield
    day_tally.reset()


def _item(kind: str = bp.READ, *, code_only: bool = False, state: str = "waiting", age_h: float = 1.0,
          domain: str = "alpha.test") -> BrowserItem:
    made = NOW - timedelta(hours=age_h)
    return BrowserItem(id=uuid.uuid4(), owner=OWNER, kind=kind, target=str(uuid.uuid4()),
                       link=f"https://www.{domain}/x", domain=domain, state=state, tries=0, next_at=made,
                       priority=bp.BACKLOG, order_at=made, code_only=code_only, created_at=made)


async def _grids(**grids: tuple[int, ...]) -> None:
    await save_settings(OWNER, run_hours={m: {d: list(h) for d in WEEKDAYS} for m, h in grids.items()})


async def _seed(*rows) -> None:
    async with db.session_factory()() as session:
        session.add_all([r for r in rows if isinstance(r, BrowserItem)])
        await session.flush()  # the items first: an attempt names its item
        session.add_all([r for r in rows if not isinstance(r, BrowserItem)])
        await session.commit()


def _attempts(item: BrowserItem, outcome: str = "done", n: int = 1) -> list[BrowserAttempt]:
    return [BrowserAttempt(owner=OWNER, item_id=item.id, kind=item.kind, session_id="s", at=AT, outcome=outcome)
            for _ in range(n)]


async def _run() -> dict | None:
    async with db.session_factory()() as session:
        got = await backlog.section(session, OWNER, DAY, START, END)
    return None if got is None else got.door


async def test_a_day_that_recorded_nothing_says_nothing(js):
    assert await _run() is None


async def test_120_waiting_and_40_settled_in_4_ticked_hours_is_10_an_hour_and_3_nights(js):
    await _grids(followup=(9, 10, 11, 12))
    waiting = [_item(code_only=True) for _ in range(120)]
    done = [_item(code_only=True, state="done") for _ in range(40)]
    await _seed(*waiting, *done, *[a for d in done for a in _attempts(d)])
    read = (await _run())["by_kind"]["followup"]["read"]
    assert read["waiting_now"] == 120
    assert read["settled_per_hour"] == 10
    assert read["nights_to_clear"] == 3  # 120 / (10 an hour over the grid's 4 ticked hours)


async def test_a_try_that_came_to_nothing_is_not_settled(js):
    await _grids(followup=(9, 10))
    done, lost = _item(code_only=True, state="done"), _item(code_only=True)
    await _seed(done, lost, *_attempts(done, n=4), *_attempts(lost, "no_result", 6))
    read = (await _run())["by_kind"]["followup"]["read"]
    assert read["settled_per_hour"] == 2


async def test_with_nothing_settled_the_rate_and_the_nights_are_unknown_not_zero(js):
    await _grids(followup=(9, 10))
    await _seed(_item(code_only=True))
    read = (await _run())["by_kind"]["followup"]["read"]
    assert read["waiting_now"] == 1 and read["settled_per_hour"] is None and read["nights_to_clear"] is None


async def test_the_oldest_wait_is_the_oldest_waiting_items_age_in_hours(js):
    await _grids(followup=(9,))
    await _seed(_item(code_only=True, age_h=5), _item(code_only=True, age_h=30), _item(code_only=True, state="done",
                                                                                          age_h=90))
    assert (await _run())["by_kind"]["followup"]["read"]["oldest_hours"] == 30


async def test_code_only_items_count_under_followup_and_the_rest_under_read_browser(js):
    await _grids(followup=(9, 10, 11, 12), read_browser=(1, 2))
    chase, other = _item(code_only=True, state="done"), _item(state="done")
    await _seed(_item(code_only=True), _item(code_only=True, kind=bp.SOURCE), _item(), _item(bp.SCAN), _item(bp.MAP),
                chase, other, *_attempts(chase, n=8), *_attempts(other, n=6))
    by = (await _run())["by_kind"]
    assert set(by["followup"]) == {"read", "source"}
    assert set(by["read_browser"]) == {"read", "scan", "map"}
    assert by["followup"]["read"]["settled_per_hour"] == 2  # 8 over the Follow up grid's 4 hours
    assert by["read_browser"]["read"]["settled_per_hour"] == 3  # 6 over Read in your browser's 2


async def test_the_closing_backlog_survives_a_tally_flush_and_a_restart(js):
    await _grids(followup=(9,))
    day_tally.add(DAY, "end:wait:followup:read", 120)
    day_tally.top(DAY, "end:oldest_h:followup:read", 40)
    await day_tally.flush(OWNER, DAY)
    day_tally.reset()  # the engine restarted
    day_tally.add(DAY - timedelta(days=1), "end:wait:followup:read", 90)
    await day_tally.flush(OWNER)
    day_tally.reset()
    history = (await _run())["by_kind"]["followup"]["read"]["history"]
    assert history == [{"day": "2026-11-18", "end_waiting": 90}, {"day": "2026-11-19", "end_waiting": 120}]


async def test_the_history_is_the_last_seven_days_only(js):
    for back in range(9):
        day_tally.add(DAY - timedelta(days=back), "end:wait:read_browser:scan", 5 + back)
    await day_tally.flush(OWNER)
    history = (await _run())["by_kind"]["read_browser"]["scan"]["history"]
    assert [h["day"] for h in history] == [(DAY - timedelta(days=b)).isoformat() for b in range(6, -1, -1)]


async def test_the_days_cover_point_records_each_kinds_closing_backlog(js):
    async with db.session_factory()() as session:
        await load_profile(session, OWNER, **WINDOW_PROFILE)
        await session.commit()
    at = datetime(2026, 11, 22, 8, 0, tzinfo=UTC)
    await _seed(_item(code_only=True, age_h=0), _item(), _item(bp.MAP, age_h=0))
    day = date(2026, 11, 22)
    async with db.session_factory()() as session:
        # what the cover point reads: its own clock decides the age, so the made rows are read at `at`
        await scorecard.record_backlog(session, OWNER, day, at)
    await day_tally.flush(OWNER, day)
    async with db.session_factory()() as session:
        tally = await day_tally.read(session, OWNER, day)
    assert tally["sums"]["end:wait:followup:read"] == 1
    assert tally["sums"]["end:wait:read_browser:read"] == 1 and tally["sums"]["end:wait:read_browser:map"] == 1
    assert "end:oldest_h:followup:read" in tally["maxes"]
