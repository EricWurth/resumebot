"""A job system's planned requests are sized to the boards owed (the owner, 2026-12-03, "1. B"): the larger of last
night's requests and the boards owed times the requests a board took when last read. Made-up groups, a fake clock."""

import math
import random
from datetime import UTC, datetime

from sqlalchemy import select

from app import db
from app.jobsearch.fetch import groups
from app.jobsearch.models import ReadGroup
from tests.support import DEFAULT_OWNER as OWNER

GROUP = "system:sysq"


def _planned(night: groups.Night, **kw) -> tuple[int, float]:
    night.expect(GROUP, kw.pop("sites", 312), **kw)
    pad = random.Random(f"{night.key}|{GROUP}|pad").uniform(*groups.PAD)
    return night.pacer(GROUP).left, pad


def test_boards_owed_over_the_boards_last_read_plan_the_requests_they_will_take():
    left, pad = _planned(groups.Night("2026-12-03", window_seconds=21600), last_requests=103, last_boards=34)
    assert left == math.ceil(math.ceil(312 * 103 / 34) * (1 + pad))
    assert left >= 312 * 103 / 34


def test_a_group_with_no_boards_stored_plans_as_before():
    left, pad = _planned(groups.Night("2026-12-03", window_seconds=21600), sites=50, last_requests=103, last_boards=0)
    assert left == math.ceil(max(103, 50 * groups.DEFAULT_PAGES) * (1 + pad))


def test_a_group_that_rested_lately_plans_the_default_pages_a_board():
    left, pad = _planned(groups.Night("2026-12-03", window_seconds=21600), last_requests=0, last_boards=34)
    assert left == math.ceil(312 * groups.DEFAULT_PAGES * (1 + pad))


def test_fewer_boards_owed_than_last_night_plan_last_nights_requests():
    left, pad = _planned(groups.Night("2026-12-03", window_seconds=21600), sites=10, last_requests=103, last_boards=34)
    assert left == math.ceil(103 * (1 + pad))


def test_a_later_call_adds_only_its_own_boards_to_the_plan_and_the_floor_is_unchanged():
    # Was: a later call changed nothing (set once). Now every call's boards are owed (2026-12-11, PRD 28.17).
    night = groups.Night("2026-12-03", window_seconds=21600)
    night.expect(GROUP, 312, last_requests=103, last_boards=34)
    night.expect(GROUP, 5, last_requests=103, last_boards=34)
    together = groups.Night("2026-12-03", window_seconds=21600)
    together.expect(GROUP, 317, last_requests=103, last_boards=34)
    assert night.pacer(GROUP).left == together.pacer(GROUP).left
    assert night.pacer(GROUP).floor == groups.floor_seconds(GROUP)


def test_a_board_is_counted_once_when_it_is_done():
    night = groups.Night("2026-12-03", window_seconds=21600)
    night.add("a", GROUP, "lane")
    night.add("b", GROUP, "lane")
    night.done("a")
    night.done("a")
    assert night.boards_done[GROUP] == 1


async def test_saving_stores_the_boards_and_a_restart_keeps_the_larger_count(js):
    at = datetime(2026, 12, 3, 3, 0, tzinfo=UTC)
    async with db.session_factory()() as session:
        session.add(ReadGroup(owner=OWNER, group_key=GROUP, last_requests=120, last_boards=40))
        await session.commit()
    async with db.session_factory()() as session:
        night = groups.Night("2026-12-03", window_seconds=21600)
        night.pacer(GROUP).done = 130
        night.add("a", GROUP, "lane")
        night.done("a")
        night.carried_boards[GROUP] = 40
        await night.save_requests(session, OWNER)
        await session.commit()
    async with db.session_factory()() as session:
        row = await session.scalar(select(ReadGroup).where(ReadGroup.owner == OWNER))
    assert (row.last_requests, row.last_boards) == (130, 40), "the larger of this process's and the carried count"
    assert at


def test_a_group_with_no_requests_per_board_known_plans_at_least_the_default_pages_for_every_board_owed():
    night = groups.Night("2026-12-04", window_seconds=21600)
    left, pad = _planned(night, sites=310, last_requests=62, last_boards=0)
    assert left == math.ceil(310 * groups.DEFAULT_PAGES * (1 + pad))


def test_the_gap_follows_the_boards_still_waiting_when_the_planned_requests_are_used_up():
    night = groups.Night("2026-12-04", window_seconds=21600)
    night.expect(GROUP, 3, last_requests=3, last_boards=3)
    for i in range(400):
        night.add(f"b{i}", GROUP, "lane")
    pacer = night.pacer(GROUP)
    pacer.left = 0
    at = pacer.end - 20000.0
    gap = pacer.gap(at, held=True)
    assert abs(gap - 20000.0 / 400) < 0.01
    assert gap >= pacer.floor


def test_the_gap_never_goes_below_the_floor_when_many_boards_wait():
    night = groups.Night("2026-12-04", window_seconds=21600)
    night.expect(GROUP, 3, last_requests=3, last_boards=3)
    for i in range(400):
        night.add(f"b{i}", GROUP, "lane")
    pacer = night.pacer(GROUP)
    pacer.left = 0
    assert pacer.gap(pacer.end - 10.0, host_pace=7.0, held=True) >= max(pacer.floor, 7.0)


def test_planned_requests_left_still_set_the_gap_when_they_outnumber_the_boards_waiting():
    night = groups.Night("2026-12-04", window_seconds=21600)
    pacer = night.pacer(GROUP)
    pacer.left = 1000
    night.add("a", GROUP, "lane")
    assert abs(pacer.gap(pacer.end - 10000.0, held=True) - 10.0) < 0.01


def _plan_in_order(calls: list[int], **kw) -> int:
    night = groups.Night("2026-12-11", window_seconds=21600)
    for n in calls:
        night.expect(GROUP, n, **kw)
    return night.pacer(GROUP).left


def test_two_parts_of_one_group_plan_the_same_whichever_begins_first():
    """Found 2026-12-11: the small part came first and a group owing 322 boards was planned for 12."""
    kw = {"last_requests": 100, "last_boards": 50}
    small_first = _plan_in_order([12, 322], **kw)
    big_first = _plan_in_order([322, 12], **kw)
    assert small_first == big_first
    assert small_first >= 322


def test_two_parts_with_no_stored_count_plan_the_same_whichever_begins_first():
    assert _plan_in_order([12, 322]) == _plan_in_order([322, 12])


def test_a_later_part_never_lowers_the_plan():
    night = groups.Night("2026-12-11", window_seconds=21600)
    night.expect(GROUP, 322, last_requests=100, last_boards=50)
    first = night.pacer(GROUP).left
    night.expect(GROUP, 12, last_requests=100, last_boards=50)
    assert night.pacer(GROUP).left >= first


class _Row:
    def __init__(self, requests: int, boards: int) -> None:
        self.last_requests, self.last_boards = requests, boards


def _save(monkeypatch, night: groups.Night, stored: _Row) -> None:
    import asyncio

    async def fake_row(session, owner, group):
        return stored

    class _S:
        async def flush(self) -> None:
            pass

    monkeypatch.setattr(groups, "group_row", fake_row)
    asyncio.run(night.save_requests(_S(), OWNER))


def _night_with_boards(owed: int, done: int, requests: int) -> groups.Night:
    night = groups.Night("2026-12-11", window_seconds=21600)
    night.expect(GROUP, owed, last_requests=0, last_boards=0)
    night.pacer(GROUP).done = requests
    for i in range(done):
        night.add(f"b{i}", GROUP, "lane")
        night.done(f"b{i}")
    return night


def test_a_night_cut_short_leaves_the_larger_stored_count(monkeypatch):
    stored = _Row(336, 336)
    _save(monkeypatch, _night_with_boards(owed=322, done=1, requests=1), stored)
    assert (stored.last_requests, stored.last_boards) == (336, 336)


def test_a_cut_night_that_read_more_than_stored_raises_it(monkeypatch):
    stored = _Row(100, 50)
    _save(monkeypatch, _night_with_boards(owed=322, done=60, requests=120), stored)
    assert (stored.last_requests, stored.last_boards) == (120, 60)




def test_two_parts_with_a_stored_count_plan_every_board_they_owe_together():
    """322 and 12 disjoint boards are 334 boards' worth, not the larger part's 322 (2026-12-11 review)."""
    kw = {"last_requests": 100, "last_boards": 50}
    night = groups.Night("2026-12-11", window_seconds=21600)
    night.expect(GROUP, 12, **kw)
    night.expect(GROUP, 322, **kw)
    assert night.plan_asked[GROUP] == 334 * 2


def _save_final(monkeypatch, night: groups.Night, stored: _Row) -> None:
    import asyncio

    async def fake_row(session, owner, group):
        return stored

    class _S:
        async def flush(self) -> None:
            pass

    monkeypatch.setattr(groups, "group_row", fake_row)
    monkeypatch.setattr("app.jobsearch.fetch.refusal_log.write_night_line", lambda group: None)
    asyncio.run(night.save(_S(), OWNER))


def test_a_checkpoint_never_lowers_the_stored_count_even_when_the_boards_so_far_are_done(monkeypatch):
    """Every board begun so far is done, but the other part has not begun: only the read's end may lower."""
    stored = _Row(336, 336)
    _save(monkeypatch, _night_with_boards(owed=40, done=40, requests=45), stored)
    assert (stored.last_requests, stored.last_boards) == (336, 336)


def test_the_end_of_a_read_with_a_site_still_queued_leaves_the_stored_count(monkeypatch):
    stored = _Row(336, 336)
    night = _night_with_boards(owed=40, done=40, requests=45)
    night.add("held", GROUP, "lane")
    _save_final(monkeypatch, night, stored)
    assert (stored.last_requests, stored.last_boards) == (336, 336)


def test_the_end_of_a_finished_read_lowers_the_stored_count(monkeypatch):
    stored = _Row(336, 336)
    _save_final(monkeypatch, _night_with_boards(owed=40, done=40, requests=45), stored)
    assert (stored.last_requests, stored.last_boards) == (45, 40)


def test_a_cut_block_then_a_finished_block_judge_each_block_by_its_own_boards(monkeypatch):
    stored = _Row(336, 336)
    night = _night_with_boards(owed=322, done=5, requests=5)
    _save_final(monkeypatch, night, stored)
    assert stored.last_requests == 336  # the cut block did not lower it
    night.new_block(21600)
    night.expect(GROUP, 3, last_requests=0, last_boards=0)
    for i in range(3):
        night.add(f"c{i}", GROUP, "lane")
        night.done(f"c{i}")
    night.pacer(GROUP).done = 8
    _save_final(monkeypatch, night, stored)
    assert (stored.last_requests, stored.last_boards) == (8, 8)
