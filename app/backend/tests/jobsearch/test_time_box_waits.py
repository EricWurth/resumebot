"""An item's time box covers its work, not its waits (release 2.39.0, lane G): the job system's lease, a pace gap
and the page gap stop the box's clock, and a box that runs out says which wait the item was last in. Fakes and tiny
seconds only, on the virtual clock."""

import asyncio

import pytest

from app.jobsearch.fetch import groups, time_box
from tests.night._clock import virtual


@virtual
async def test_a_wait_does_not_count_against_the_box():
    async with time_box.box(0.2):
        async with time_box.waiting("a gap"):
            await asyncio.sleep(0.5)  # longer than the whole box
        await asyncio.sleep(0.01)


@virtual
async def test_work_that_runs_over_is_cut_off_and_says_its_last_wait():
    with pytest.raises(TimeoutError):
        async with time_box.box(0.1) as made:
            async with time_box.waiting("the pace of a host"):
                await asyncio.sleep(0.05)
            await asyncio.sleep(1)
    assert "the pace of a host" in made.ran_out()
    assert made.waited >= 0.04


@virtual
async def test_a_wait_inside_a_wait_is_one_wait():
    async with time_box.box(0.1):
        async with time_box.waiting("outer"):
            async with time_box.waiting("inner"):
                await asyncio.sleep(0.15)
            await asyncio.sleep(0.15)


@virtual
async def test_the_work_before_a_wait_still_counts():
    with pytest.raises(TimeoutError):
        async with time_box.box(0.15):
            await asyncio.sleep(0.1)
            async with time_box.waiting("a gap"):
                await asyncio.sleep(0.3)
            await asyncio.sleep(0.2)  # 0.1 + 0.2 of work is over the box


@virtual
async def test_outside_a_box_a_wait_changes_nothing():
    async with time_box.waiting("a gap"):
        await asyncio.sleep(0)


@virtual
async def test_waiting_for_the_job_system_lease_is_not_work(monkeypatch):
    """Two sites of one job system: the second waits for the first's lease; its box does not run while it does."""
    monkeypatch.setattr(groups, "is_system", lambda group: True)
    monkeypatch.setattr(groups, "group_of_host", lambda host: "sys")
    monkeypatch.setattr(groups, "key_of", lambda host: host)
    async def holder():
        async with groups.page_turn_lease("one.example"):
            await asyncio.sleep(0.4)

    task = asyncio.create_task(holder())
    await asyncio.sleep(0.02)
    async with time_box.box(0.2):
        async with groups.page_turn_lease("two.example"):  # waits about 0.38 s for the lease, over the box
            await asyncio.sleep(0.01)
    await task
