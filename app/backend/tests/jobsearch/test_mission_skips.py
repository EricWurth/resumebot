"""The ticked hours a mission did not run in are kept (docs/PRD.md 25.14): `record.skip` puts the hour cell of each
(mission, reason) in the day's tally, so a door can say how many hours a mission was held and why. Fakes only."""

from datetime import UTC, datetime, timedelta

import pytest

from app import db
from app.jobsearch.missions import record
from app.jobsearch.work import day_tally, hours
from tests.support import OWNER

NOON = datetime(2026, 12, 2, 17, 5, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _fresh(js):
    day_tally.reset()
    record.forget_skips()
    yield
    day_tally.reset()
    record.forget_skips()


async def _sets() -> dict:
    async with db.session_factory()() as session:
        return (await day_tally.read(session, OWNER, hours.day_of(NOON)))["sets"]


async def test_twelve_looks_over_three_hours_are_three_held_hours():
    for i in range(12):
        record.skip("read_mail", "held_wait", now=float(i), when=NOON + timedelta(minutes=20 * i))
    got = (await _sets())["skip:read_mail:held_wait"]
    assert len(got) == len({hours.cell_start(NOON + timedelta(minutes=20 * i)).isoformat() for i in range(12)})
    assert len(got) >= 3


async def test_two_reasons_in_one_hour_are_two_sets():
    record.skip("read_mail", "search_paused", now=0.0, when=NOON)
    record.skip("read_mail", "peak_hours", now=1.0, when=NOON)
    sets = await _sets()
    assert len(sets["skip:read_mail:search_paused"]) == 1
    assert len(sets["skip:read_mail:peak_hours"]) == 1


async def test_the_log_line_keeps_its_hourly_dedupe():
    assert record.skip("read_mail", "held_wait", now=0.0, when=NOON)
    assert not record.skip("read_mail", "held_wait", now=60.0, when=NOON + timedelta(minutes=1))
    assert len((await _sets())["skip:read_mail:held_wait"]) == 1


async def test_an_unavailable_tally_does_not_break_a_skip(monkeypatch):
    def broken(*a, **k):
        raise RuntimeError("no tally")

    monkeypatch.setattr(day_tally, "member", broken)
    assert record.skip("read_mail", "held_wait", now=0.0, when=NOON)
