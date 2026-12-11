"""Nights played through the harness (`run`): the baseline clean night, and the edges it is played on. Made-up hosts and
roles only; no network, no browser, no model; every night is on the virtual clock, so a night of hours takes seconds."""

import functools

import pytest

from tests.night import Board, Scenario, assert_clean, run
from tests.night._clock import Clock, run_virtual
from tests.night._fakelane import FakeLanes, Lane
from tests.night._ledger import Ledger
from tests.night._seeds import SEEDS
from tests.support import made_once_for_the_run

NIGHT = frozenset(range(1, 7))
GRID = {d: NIGHT for d in range(7)}
SYSTEM = "jobs"
A, B, C = "a.example.test", "b.example.test", "c.example.test"


def baseline(seed: int) -> Scenario:
    """S1: three employers' boards on one calm job system, ordinary roles, a day's ticked hours from 1 to 7 AM; the
    night ends with the backup."""
    return Scenario(
        grid=GRID, group_of={A: SYSTEM, B: SYSTEM, C: SYSTEM}, calm=frozenset({SYSTEM}), seed=seed,
        boards=(Board(A, "Alpha Works", SYSTEM, ("Director of Programs", "Director of Data")),
                Board(B, "Bravo Works", SYSTEM, ("Director of Operations",)),
                Board(C, "Charlie Works", SYSTEM, ("Director of People", "Payroll Specialist"))))


@functools.cache
def played(seed: int):
    """S1 on `seed`, played once for the run (`made_once_for_the_run`), not once for each worker that reads it."""
    return made_once_for_the_run(f"s1-{seed}", lambda: run(baseline(seed)))


@pytest.mark.parametrize("seed", SEEDS)
def test_s1_a_clean_night_breaks_no_rule(seed):
    trace = played(seed)
    assert {r.scope for r in trace.rows if r.via == "plain"} >= {A, B, C}, "every board was read"
    assert len(trace.reads) == 5 and all(r.kept for r in trace.reads), "every role is kept"
    assert len(trace.backups) == 1 and trace.alive == ()
    assert_clean(trace)


def test_s1_the_same_seed_gives_the_same_night_and_another_seed_another_one():
    again = run(baseline(1))
    first = played(1)
    assert again.rows == first.rows and again.reads == first.reads and again.backups == first.backups
    assert [r.t for r in first.rows] != [r.t for r in played(2).rows], "a seed draws its own offsets and gaps"


def test_a_lane_that_takes_work_and_never_answers_leaves_a_lease_open_and_one_that_answers_closes_it():
    ledger = Ledger()
    answered: list[str] = []

    async def take() -> list[str]:
        return ["item-1"]

    async def answer(item: str) -> None:
        answered.append(item)

    async def main(clock: Clock):
        lanes = FakeLanes(ledger, clock)
        await lanes.work(Lane("quick"), take, answer)
        await lanes.work(Lane("lost", "never"), take, answer)
        await lanes.work(Lane("echo", "twice"), take, answer)
        with pytest.raises(RuntimeError, match="crashed"):
            await lanes.work(Lane("broken", "crash"), take, answer)

    run_virtual(main)
    assert answered == ["item-1", "item-1", "item-1"]
    assert [(lease.actor_id, lease.end is None) for lease in ledger.leases] == [
        ("quick#1", False), ("lost#1", True), ("echo#1", False), ("broken#1", True)]
    assert len(ledger.handovers) == 4


def test_a_lane_with_an_unknown_script_is_refused_at_once():
    with pytest.raises(ValueError, match="script"):
        Lane("x", "sometimes")
