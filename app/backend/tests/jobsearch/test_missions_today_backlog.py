"""The page's per-mission figure carries the browser queue's backlog on the two grids that take it (Read in your browser
and Follow up; docs/PRD.md 25.14, 50.5): each kind with something waiting, the oldest age, the items settled an hour and
the nights to clear, from the `backlog` figure's door. Made-up items, an injected clock."""

from datetime import UTC, date, datetime, timedelta

import pytest

from app import db
from app.jobsearch.figures import backlog
from app.jobsearch.missions import measures, record
from app.jobsearch.profile.schema import WEEKDAYS
from app.jobsearch.work import day_tally
from tests.jobsearch.test_figures_backlog import _attempts, _seed
from tests.jobsearch.test_figures_backlog import _item as _made
from tests.support import OWNER, pin_clock, save_settings

NOW = datetime(2026, 12, 3, 13, 0, tzinfo=UTC)
DAY = date(2026, 12, 3)


@pytest.fixture(autouse=True)
def _clock(js, monkeypatch):
    pin_clock(monkeypatch, NOW, "UTC")
    monkeypatch.setattr(backlog, "utc_now", lambda: NOW)
    day_tally.reset()
    record.forget_skips()
    yield
    day_tally.reset()
    record.forget_skips()


def _item(*args, **kw):
    item = _made(*args, **kw)  # the made-up item's times are set against the other file's clock: set them against ours
    age = kw.get("age_h", 1.0)
    item.next_at = item.order_at = item.created_at = NOW - timedelta(hours=age)
    return item


async def _grids(**grids: tuple[int, ...]) -> None:
    await save_settings(OWNER, run_hours={m: {d: list(h) for d in WEEKDAYS} for m, h in grids.items()})


async def _today() -> dict:
    async with db.session_factory()() as session:
        return await measures.today(session, OWNER, NOW)


async def test_followup_carries_only_the_code_only_kinds_and_read_browser_the_rest():
    await _grids(followup=(9, 10, 11, 12), read_browser=(9, 10))
    await _seed(_item(code_only=True), _item(code_only=True, kind="source"), _item(), _item("scan"), _item("map"))
    got = await _today()
    assert [k["kind"] for k in got[record.FOLLOWUP]["backlog"]["kinds"]] == ["read", "source"]
    assert [k["kind"] for k in got[record.BROWSER]["backlog"]["kinds"]] == ["read", "scan", "map"]


async def test_120_waiting_and_40_settled_in_4_ticked_hours_is_10_an_hour():
    await _grids(followup=(9, 10, 11, 12))
    waiting = [_item(code_only=True, age_h=14) for _ in range(120)]
    done = [_item(code_only=True, state="done") for _ in range(40)]
    attempts = [a for d in done for a in _attempts(d)]
    start, _ = backlog_window()
    for a in attempts:
        a.at = start.replace(hour=10)
    await _seed(*waiting, *done, *attempts)
    one = (await _today())[record.FOLLOWUP]["backlog"]["kinds"][0]
    assert (one["label"], one["waiting"], one["oldest_hours"], one["per_hour"]) == ("reads", 120, 14, 10)


async def test_one_waiting_is_worded_in_the_singular():
    await _grids(read_browser=(9,))
    await _seed(_item("map"))
    assert (await _today())[record.BROWSER]["backlog"]["kinds"][0]["label"] == "map"


async def test_nothing_waiting_gives_no_backlog_and_leaves_the_other_keys_as_they_were():
    await _grids(read_browser=(9, 10))
    await _seed(_item(state="done"))
    got = (await _today())[record.BROWSER]
    assert got is None or "backlog" not in got
    assert (await _today())[record.GO] is None


def backlog_window():
    from app.jobsearch.pool import cost_report

    return cost_report.window(DAY)
