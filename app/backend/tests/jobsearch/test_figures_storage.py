"""The figure `storage` (docs/PRD.md path 50.5): what the backup and the old-bodies clear recorded for a day, door
only. Made-up numbers in the day tally; the disk and the data folder are faked; no clock but the day given."""

from datetime import UTC, date, datetime

import pytest

from app import db
from app.jobsearch.figures import storage
from app.jobsearch.work import day_tally
from tests.support import OWNER

DAY = date(2026, 11, 22)
KEY = "day:2026-11-22"
GB = 1024 ** 3


@pytest.fixture(autouse=True)
def _clean(js, monkeypatch):
    day_tally.reset()
    monkeypatch.setattr(storage, "_disk_free_gb", lambda: 41.5)
    yield
    day_tally.reset()


async def _figure(day: date = DAY):
    async with db.read_session_factory()() as reader:
        return await storage.section(reader, OWNER, day, datetime(2026, 11, 22, tzinfo=UTC),
                                     datetime(2026, 11, 23, tzinfo=UTC))


def _backup(day: date, key: str, size: float, seconds: float) -> None:
    day_tally.add(day, "backup:seconds", seconds)
    day_tally.add(day, "backup:writes")
    day_tally.add(day, "backup:bytes", size)
    day_tally.add(day, "backup:ok")
    day_tally.member(day, "backup:covered", key)
    day_tally.member(day, "backup:at", "2026-11-22T08:00:00+00:00")


async def test_with_nothing_recorded_the_section_is_none_not_a_zero():
    assert await _figure() is None


async def test_a_backup_of_two_gigabytes_in_ninety_seconds_says_both_and_the_day_is_covered():
    _backup(DAY, KEY, 2 * GB, 90)
    door = (await _figure()).door
    assert door["last_backup"] == {"at": "2026-11-22T08:00:00+00:00", "seconds": 90.0, "mb": 2048.0, "ok": True}
    assert door["covered"] is True and door["failed_attempts"] == 0 and door["disk_free_gb"] == 41.5


async def test_a_failed_attempt_counts_and_leaves_the_day_uncovered():
    day_tally.add(DAY, "backup:failed")
    door = (await _figure()).door
    assert door["failed_attempts"] == 1 and door["covered"] is False and door["last_backup"] is None


async def test_the_size_trend_lists_the_days_that_had_a_backup():
    _backup(date(2026, 11, 20), "day:2026-11-20", 1 * GB, 60)
    _backup(DAY, KEY, 2 * GB, 90)
    assert (await _figure()).door["size_trend_mb"] == [{"day": "2026-11-20", "mb": 1024.0},
                                                       {"day": "2026-11-22", "mb": 2048.0}]


async def test_the_bodies_owed_and_the_days_to_clear_them():
    day_tally.top(DAY, "bodies:owed", 1000)
    day_tally.add(DAY, "bodies:cleared", 250)
    assert (await _figure()).door["bodies"] == {"owed": 1000, "eta_days": 4.0}
    day_tally.reset()
    day_tally.top(DAY, "bodies:owed", 1000)
    assert (await _figure()).door["bodies"] == {"owed": 1000, "eta_days": None}
