"""The night's time ledger (2.48.0, `work/clock.py`): worker-seconds by function with the waits split by category, the
owner's pace left out of the work, wall-seconds that never exceed the window. An injected clock: no sleeps."""

import asyncio

import pytest

from app.jobsearch.fetch import time_box
from app.jobsearch.work import clock, functions


class Tick:
    """The injected clock: `t` moves when a test says."""

    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


@pytest.fixture
def tick(monkeypatch):
    clock.reset()
    fake = Tick()
    monkeypatch.setattr(clock, "PERF", fake)
    yield fake
    clock.reset()


A, B = functions.READING_SITES, functions.PARSING


def test_nested_spans_in_one_task_are_exclusive_and_the_wall_is_counted_once(tick):
    with clock.span(A):
        tick.t = 1.0
        with clock.span(A):
            tick.t = 4.0
        tick.t = 6.0
    row = clock.snapshot()[A]
    assert row["w"] == pytest.approx(6.0), "the inner span's 3 seconds are taken out of the outer's 6, then added back"
    assert row["spans"] == 2
    assert row["c"] == pytest.approx(6.0), "the function's wall-seconds: the time at least one span was open"


def test_spans_of_different_functions_nest_without_double_counting(tick):
    with clock.span(A):
        tick.t = 2.0
        with clock.span(B):
            tick.t = 5.0
        tick.t = 6.0
    got = clock.snapshot()
    assert got[A]["w"] == pytest.approx(3.0) and got[B]["w"] == pytest.approx(3.0)
    assert got[A]["w"] + got[B]["w"] == pytest.approx(6.0)


async def test_spans_of_concurrent_child_tasks_are_inclusive_and_w_never_goes_negative(tick):
    async def child():
        with clock.span(A):
            tick.t += 2.0
            await asyncio.sleep(0)
            tick.t += 1.0

    with clock.span(A):
        await asyncio.gather(child(), child())
    row = clock.snapshot()[A]
    # the parent's own 6 seconds, and the two children's 5 and 4 (each task's own time, in parallel): none is taken
    # out of another's
    assert row["w"] == pytest.approx(15.0) and row["w"] >= 0.0
    assert row["c"] <= tick.t + 1e-9, "the wall-seconds are never more than the time that passed"
    assert row["spans"] == 3


def test_the_wall_of_a_function_with_a_span_open_never_exceeds_the_window(tick):
    with clock.span(A):
        tick.t = 10.0
        first = clock.snapshot()[A]["c"]
        tick.t = 25.0
        second = clock.snapshot()[A]["c"]
    assert first == pytest.approx(10.0) and second - first == pytest.approx(15.0)


def test_a_pace_dwell_offset_or_page_gap_wait_is_left_out_of_w_net_and_a_lease_or_turn_wait_stays(tick):
    with clock.span(A):
        with clock.wait("pace"):
            tick.t = 5.0
        with clock.wait("dwell"):
            tick.t = 6.0
        with clock.wait("offset"):
            tick.t = 7.0
        with clock.wait("page_gap"):
            tick.t = 8.0
        with clock.wait("lease"):
            tick.t = 10.0
        with clock.wait("turn_wait"):
            tick.t = 11.0
        tick.t = 14.0
    row = clock.snapshot()[A]
    assert row["w"] == pytest.approx(14.0)
    assert clock.w_net(row["w"], row["cats"]) == pytest.approx(14.0 - (5 + 1 + 1 + 1))
    split = clock.split(row["w"], row["cats"])
    assert split["lease"] == pytest.approx(2.0) and split["turn_wait"] == pytest.approx(1.0)
    assert split["other"] == pytest.approx(14.0 - 11.0), "other is W less what the categories explain: never hidden"


def test_a_wait_inside_a_wait_of_one_task_is_the_same_wait_and_a_wait_outside_a_span_records_nothing(tick):
    with clock.wait("pace"):  # no span: nothing is recorded
        tick.t = 1.0
    with clock.span(A):
        with clock.wait("lease"):
            with clock.wait("pace"):  # inside the lease wait: part of it
                tick.t = 4.0
    row = clock.snapshot()[A]
    assert row["cats"] == {"lease": pytest.approx(3.0)}


def test_cpu_time_of_a_synchronous_stretch_is_its_own_category(tick, monkeypatch):
    thread = Tick()
    monkeypatch.setattr(clock, "THREAD", thread)
    with clock.span(A):
        with clock.cpu():
            thread.t = 0.5
            tick.t = 0.6
    assert clock.snapshot()[A]["cats"]["cpu"] == pytest.approx(0.5)


async def test_time_boxs_waiting_records_its_kind_box_or_no_box(tick):
    with clock.span(A):
        async with time_box.waiting("no box here", "pace"):
            tick.t = 3.0
        async with time_box.box(100):
            async with time_box.waiting("in a box", "lease"):
                tick.t = 5.0
    cats = clock.snapshot()[A]["cats"]
    assert cats == {"pace": pytest.approx(3.0), "lease": pytest.approx(2.0)}


def test_what_the_categories_explain_is_capped_at_w_when_concurrent_children_wait_at_once():
    split = clock.split(4.0, {"net": 3.0, "lease": 3.0})
    assert sum(split.values()) == pytest.approx(4.0) and split["other"] == pytest.approx(0.0)


def test_an_items_line_says_where_its_time_went_from_its_span_with_the_pace_left_out_of_the_work(tick):
    from app.jobsearch.browser import code as bc

    with functions.doing(functions.READING_ROLE_PAGES, item="1"), clock.span(functions.READING_ROLE_PAGES):
        acc = functions.accumulator()
        assert acc is not None
        acc.add(bytes_down=3000, loads=1, reqs=2)
        with clock.span(functions.READING_ROLE_PAGES):  # a nested step of the same item: its waits count for the item
            with clock.wait("page_gap"):
                tick.t = 8.0
        with clock.wait("net"):
            tick.t = 10.0
        said = bc._closed(bc.SETTLED, "text")
    assert said["kb"] == 3 and said["work_s"] == pytest.approx(2.0)
    assert said["waits"] == "page_gap:8.0,net:2.0"
