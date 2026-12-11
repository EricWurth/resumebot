"""3.0.0 (docs/PRD.md 28.17): a turn or pace cut by the read's own time-out says the read ran out of its time, not
that the turn "did not come" or the pace "ran past" (words that read as a fault of the site). Made-up groups."""

import pytest

from app.jobsearch.fetch import groups
from tests.jobsearch.test_groups_kanban import GROUP, Reader, _spin
from tests.jobsearch.test_groups_kanban import clock as clock
from tests.jobsearch.test_read_groups import systems as systems


async def test_a_turn_that_did_not_come_before_the_reads_end_says_the_read_ran_out_of_its_time(clock):
    groups.set_ready("code", {GROUP: 1})
    turn = Reader(GROUP, "board-x", groups.TURN, deadline=clock[0])
    await _spin()
    await turn.task
    assert isinstance(turn.error, groups.TurnTimeUp)
    assert str(turn.error).startswith("the read ran out of its time")


async def test_a_paced_wait_cut_by_the_reads_end_says_the_read_ran_out_of_its_time(systems, monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(groups, "now", lambda: clock[0])
    night = groups.Night("n", window_seconds=20_000.0)
    night.pacer("system:sysa").left = 2
    monkeypatch.setattr(groups, "ACTIVE", night)
    await groups.pace_wait("acme.sysa.test", 1.0)
    with pytest.raises(groups.TurnTimeUp) as got:
        await groups.pace_wait("acme.sysa.test", 1.0, deadline=clock[0] + 30.0)
    assert str(got.value).startswith("the read ran out of its time")
