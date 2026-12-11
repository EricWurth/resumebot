"""Kanban at a job system's lease (the owner, 2026-12-03: "the card more to the right goes first before starting new
work. So in this case, leads we already have go before new reads."): while an item read or source of a job system's
group could run now, a new board's turn waits for the group's lease and the item takes it; with none ready the turns
hand on as before. Docs owed: PRD (the group lease; the browser queue). Made-up groups, a replaced clock, no network."""

import asyncio

import pytest

from app.jobsearch.fetch import groups, time_box

GROUP = "system:kanbana"
OTHER = "system:kanbanb"


@pytest.fixture
def clock(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(groups, "now", lambda: now[0])
    groups._READY.clear()
    yield now
    groups._READY.clear()


async def _spin():
    for _ in range(5):
        await asyncio.sleep(0)


class Reader:
    """One read: takes a turn of the given kind, signals when it holds the lease, and keeps it until released."""

    def __init__(self, group, site, kind, deadline=None):
        self.have, self.release = asyncio.Event(), asyncio.Event()
        self.error = None
        self.task = asyncio.create_task(self._run(group, site, kind, deadline))

    async def _run(self, group, site, kind, deadline):
        try:
            async with groups.site_turn(group, site, kind, deadline=deadline):
                self.have.set()
                await self.release.wait()
        except groups.TurnTimeUp as exc:
            self.error = exc

    async def finish(self):
        self.release.set()
        await self.task


async def test_a_turn_stands_back_at_a_free_lease_while_an_item_is_ready_and_the_item_takes_it(clock):
    groups.set_ready("code", {GROUP: 1})
    turn = Reader(GROUP, "board-x", groups.TURN)
    await _spin()
    assert not turn.have.is_set(), "a new board's read does not start while a held role's item could"
    item = Reader(GROUP, "item-site", groups.SINGLE)
    await _spin()
    assert item.have.is_set(), "the item takes the free lease although a turn is queued"
    await item.finish()
    await _spin()
    assert not turn.have.is_set(), "still an item ready: the turn keeps standing back"
    groups.set_ready("code", {})
    await _spin()
    assert turn.have.is_set(), "no item ready any more: the turn goes on"
    await turn.finish()


async def test_a_turn_queued_behind_a_turn_goes_after_a_waiting_item_at_the_hand_on(clock):
    first = Reader(GROUP, "board-a", groups.TURN)
    await _spin()
    second = Reader(GROUP, "board-b", groups.TURN)
    item = Reader(GROUP, "item-site", groups.SINGLE)
    await _spin()
    groups.set_ready("code", {GROUP: 1})
    await first.finish()
    await _spin()
    assert item.have.is_set() and not second.have.is_set()
    await item.finish()
    groups.set_ready("code", {})
    await _spin()
    assert second.have.is_set()
    await second.finish()


async def test_a_turn_queued_behind_a_turn_stands_back_for_a_ready_item_that_has_not_asked_yet(clock):
    first = Reader(GROUP, "board-a", groups.TURN)
    await _spin()
    second = Reader(GROUP, "board-b", groups.TURN)
    await _spin()
    groups.set_ready("code", {GROUP: 2})
    await first.finish()
    await _spin()
    assert not second.have.is_set(), "the lease is free and left for the item"
    assert GROUP not in groups.held_sites(), "a free lease hides no group from the queue"
    groups.set_ready("code", {})
    await _spin()
    assert second.have.is_set()
    await second.finish()


async def test_with_no_item_ready_the_turns_hand_on_to_each_other_as_before(clock):
    first = Reader(GROUP, "board-a", groups.TURN)
    await _spin()
    second = Reader(GROUP, "board-b", groups.TURN)
    await _spin()
    await first.finish()
    await _spin()
    assert second.have.is_set()
    await second.finish()


async def test_a_note_older_than_the_limit_reads_as_none(clock):
    groups.set_ready("code", {GROUP: 3})
    assert groups.ready_for(GROUP) == 3
    clock[0] += groups.READY_TTL + 1
    assert groups.ready_for(GROUP) == 0
    turn = Reader(GROUP, "board-x", groups.TURN)
    await _spin()
    assert turn.have.is_set(), "a taker that stopped asking holds no board back"
    await turn.finish()


async def test_one_takers_ask_never_wipes_another_takers_note(clock):
    groups.set_ready("code", {GROUP: 1})
    groups.set_ready("session", {GROUP: 1, OTHER: 2})
    groups.set_ready("session", {})
    assert groups.ready_for(GROUP) == 1 and groups.ready_for(OTHER) == 0
    groups.set_ready("code", [])
    assert groups.ready_for(GROUP) == 0


async def test_a_note_in_one_group_holds_no_turn_of_another(clock):
    groups.set_ready("code", {OTHER: 1})
    turn = Reader(GROUP, "board-x", groups.TURN)
    await _spin()
    assert turn.have.is_set()
    await turn.finish()


async def test_a_waiting_batch_goes_before_a_board_turn_and_after_an_item(clock):
    holder = Reader(GROUP, "board-a", groups.TURN)
    await _spin()
    turn = Reader(GROUP, "board-b", groups.TURN)
    batch = Reader(GROUP, "site-c", groups.BATCH)
    item = Reader(GROUP, "item-site", groups.SINGLE)
    await _spin()
    await holder.finish()
    await _spin()
    assert item.have.is_set() and not batch.have.is_set() and not turn.have.is_set()
    await item.finish()
    await _spin()
    assert batch.have.is_set() and not turn.have.is_set()
    await batch.finish()
    await _spin()
    assert turn.have.is_set()
    await turn.finish()


async def test_the_yield_ends_after_its_bound_if_no_item_took_the_lease(clock):
    groups.set_ready("code", {GROUP: 1})
    turn = Reader(GROUP, "board-x", groups.TURN)
    await _spin()
    assert not turn.have.is_set()
    clock[0] += groups.YIELD_SECONDS - 1
    groups.set_ready("code", {GROUP: 1})  # the taker keeps asking: a fresh note
    await _spin()
    assert not turn.have.is_set(), "inside the bound"
    clock[0] += 2
    groups.set_ready("code", {GROUP: 1})  # a fresh note; the bound, not the note, ends the yield
    await _spin()
    assert turn.have.is_set()
    await turn.finish()


async def test_a_yielded_turn_whose_deadline_passes_ends_with_the_time_up_and_leaves_no_queue_entry(clock):
    groups.set_ready("code", {GROUP: 1})
    turn = Reader(GROUP, "board-x", groups.TURN, deadline=clock[0])
    await _spin()
    await turn.task
    assert isinstance(turn.error, groups.TurnTimeUp), "nothing read: the board goes on the next night"
    assert groups._lease(GROUP).queue == []


async def test_a_yielded_turn_released_by_the_note_takes_the_lease_and_runs(clock):
    groups.set_ready("code", {GROUP: 1})
    turn = Reader(GROUP, "board-x", groups.TURN, deadline=clock[0] + 500)
    await _spin()
    groups.set_ready("code", {})
    await _spin()
    assert turn.have.is_set() and turn.error is None
    await turn.finish()


async def test_the_boxs_clock_stays_stopped_while_a_turn_stands_back(clock):
    groups.set_ready("code", {GROUP: 1})
    seen = []

    async def work():
        async with time_box.box(100) as box:
            seen.append(box)
            async with groups.site_turn(GROUP, "board-x", groups.TURN):
                pass

    task = asyncio.create_task(work())
    await _spin()
    assert seen and seen[0].depth == 1, "the wait for the lease is a wait the box does not count"
    groups.set_ready("code", {})
    await task


async def test_a_yield_never_lets_two_sites_of_a_group_read_at_once(clock):
    groups.set_ready("code", {GROUP: 1})
    turn = Reader(GROUP, "board-x", groups.TURN)
    item = Reader(GROUP, "item-site", groups.SINGLE)
    await _spin()
    assert item.have.is_set() and not turn.have.is_set()
    other_item = Reader(GROUP, "item-other", groups.SINGLE)
    await _spin()
    assert not other_item.have.is_set(), "one site of a group at a time: the second item waits"
    await item.finish()
    await _spin()
    assert other_item.have.is_set() and not turn.have.is_set()
    await other_item.finish()
    groups.set_ready("code", {})
    await _spin()
    assert turn.have.is_set()
    await turn.finish()


def test_the_yield_bound_is_two_minutes():
    """R-BRD-20: the bound of a board turn's yield is the owner's 120 seconds."""
    assert groups.YIELD_SECONDS == 120.0


async def test_a_board_holding_the_lease_keeps_it_when_an_item_becomes_ready_and_the_item_waits_for_its_end(clock):
    """R-BRD-20: a board in flight is never cut; the ready item waits for the board's end, not the other way."""
    board = Reader(GROUP, "board-x", groups.TURN)
    await _spin()
    assert board.have.is_set()
    item = Reader(GROUP, "item-site", groups.SINGLE)
    await _spin()
    groups.set_ready("code", {GROUP: 1})
    await _spin()
    clock[0] += groups.YIELD_SECONDS + 1
    groups.set_ready("code", {GROUP: 1})
    await _spin()
    assert board.have.is_set() and not board.task.done()
    assert not item.have.is_set()
    assert groups._lease(GROUP).site == "board-x"
    await board.finish()
    await _spin()
    assert item.have.is_set()
    await item.finish()
