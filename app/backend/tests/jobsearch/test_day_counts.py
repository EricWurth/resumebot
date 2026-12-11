"""The traffic counters carried into the day's tally (`fetch/day_counts.py`) and read by the scorecard: a day's
downloads, hosts and browser peak are the whole day's whatever restarted in it. Fakes only: the meter's own counters,
the test database, an injected clock."""

import json
import uuid
from datetime import UTC, date, datetime

import pytest

from app import db
from app.jobsearch import facts
from app.jobsearch.fetch import day_counts, traffic
from app.jobsearch.models import AgentSpend
from app.jobsearch.work import day_tally, scorecard
from tests.support import OWNER

DAY = date(2026, 12, 1)
NOON = datetime(2026, 12, 1, 17, 0, tzinfo=UTC)  # the owner's day is the 1st at this moment in any US zone


@pytest.fixture(autouse=True)
def _fresh(js):
    def clear():
        traffic.new_night()
        for counter in (traffic._plain, traffic._pages, traffic._unchanged):
            counter[:] = [0] * len(counter)
        day_tally.reset()
        day_counts.reset()

    clear()
    yield
    clear()


async def _card(**kw) -> dict:
    async with db.session_factory()() as session:
        return await scorecard.measure(session, OWNER, DAY, **kw)


def _restart() -> None:
    """The process starts again: memory is empty (the counters, the hosts, the peak, what was last noted)."""
    for counter in (traffic._plain, traffic._pages, traffic._unchanged):
        counter[:] = [0] * len(counter)
    traffic.new_night()
    day_tally.reset()
    day_counts.reset()


async def test_the_days_figures_are_the_sum_across_a_restart():
    traffic.plain_request("a.example.test")
    traffic.plain_bytes(1_000, "a.example.test")
    traffic.page_load("p.example.test")
    traffic.page_bytes(4_000)
    day_counts.note(NOON)
    await day_tally.flush(OWNER)
    _restart()
    traffic.plain_request("b.example.test")
    traffic.plain_request("b.example.test")
    traffic.plain_bytes(500, "b.example.test")
    traffic.page_load("q.example.test")
    traffic.page_bytes(2_000)
    day_counts.note(NOON)
    await day_tally.flush(OWNER)
    card = await _card()
    assert card["counters_measured"] is True
    assert card["downloaded"] == {"plain_requests": 3, "plain_bytes": 1_500, "page_loads": 2, "page_bytes": 6_000,
                                  "total_bytes": 7_500}


async def test_the_hosts_of_the_two_processes_are_one_union():
    traffic.plain_request("a.example.test")
    traffic.page_load("p.example.test")
    day_counts.note(NOON)
    await day_tally.flush(OWNER)
    _restart()
    traffic.plain_request("A.example.test")
    traffic.plain_request("b.example.test")
    traffic.page_load("p.example.test")
    day_counts.note(NOON)
    card = await _card()  # the unflushed part of this process is folded in
    assert card["sites_reached"]["plain_hosts"] == 2 and card["sites_reached"]["browser_hosts"] == 1


async def test_the_peak_is_the_largest_of_the_processes():
    traffic.memory(3_000)
    day_counts.note(NOON)
    await day_tally.flush(OWNER)
    _restart()
    traffic.memory(2_000)
    day_counts.note(NOON)
    await day_tally.flush(OWNER)
    assert (await _card())["browser_peak_bytes"] == 3_000


async def test_a_second_note_adds_only_what_changed():
    traffic.plain_request("a.example.test")
    day_counts.note(NOON)
    day_counts.note(NOON)
    traffic.plain_request("a.example.test")
    day_counts.note(NOON)
    await day_tally.flush(OWNER)
    assert (await _card())["downloaded"]["plain_requests"] == 2


async def test_work_before_the_engine_began_counting_leaves_the_figures_unknown_not_zero():
    async with db.session_factory()() as session:
        session.add(AgentSpend(owner=OWNER, session_id="s", kind="scout", cost_usd=1.0,
                               at=datetime(2026, 12, 1, 14, 0, tzinfo=UTC)))
        await facts.put(session, OWNER, day_tally.key_of(DAY), json.dumps(
            {"sums": {"plain_requests": 9, "plain_bytes": 90}, "maxes": {}, "sets": {},
             "first_at": "2026-12-01T20:00:00+00:00"}))
        await session.commit()
    card = await _card()
    assert card["counters_measured"] is False
    assert card["downloaded"]["plain_requests"] is None and card["downloaded"]["total_bytes"] is None
    assert card["browser_peak_bytes"] is None and card["sites_reached"]["plain_hosts"] is None
    assert card["counters_from"] == "2026-12-01T20:00:00+00:00"


async def test_counting_that_began_before_the_first_work_is_measured():
    async with db.session_factory()() as session:
        session.add(AgentSpend(owner=OWNER, session_id=str(uuid.uuid4()), kind="scout", cost_usd=1.0,
                               at=datetime(2026, 12, 1, 14, 0, tzinfo=UTC)))
        await facts.put(session, OWNER, day_tally.key_of(DAY), json.dumps(
            {"sums": {"plain_requests": 9}, "maxes": {}, "sets": {}, "first_at": "2026-12-01T06:00:00+00:00"}))
        await session.commit()
    card = await _card()
    assert card["counters_measured"] is True and card["downloaded"]["plain_requests"] == 9


async def test_a_second_minute_with_nothing_new_takes_no_turn():
    """Deep review 2, item 57 (docs/PRD.md 28.8c): the hosts and the peak already noted are not written again, so a
    flush of a quiet minute has nothing pending and takes no writer's turn."""
    traffic.plain_request("a.example.test")
    traffic.page_load("p.example.test")
    traffic.memory(3_000)
    day_counts.note(NOON)
    await day_tally.flush(OWNER)
    day_counts.note(NOON)
    assert day_tally._pending_days() == set()
    traffic.plain_request("b.example.test")  # a new host and a larger peak are written
    traffic.memory(4_000)
    day_counts.note(NOON)
    assert day_tally._pending_days() == {DAY}
    await day_tally.flush(OWNER)
    card = await _card()
    assert card["sites_reached"]["plain_hosts"] == 2 and card["browser_peak_bytes"] == 4_000
