"""A daily schedule holds one time or several: the soonest after the last run comes next, a stored single time is
unchanged, and the words list them."""

from datetime import UTC, datetime

import pytest

from app.jobsearch.missions import core as missions


def utc(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 4, day, hour, minute, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _utc_zone(monkeypatch):
    from app.settings import settings
    monkeypatch.setattr(settings, "timezone", "UTC")


def test_a_single_time_is_stored_as_before():
    assert missions.check_schedule({"kind": "daily", "at": "5:30"}) == {"kind": "daily", "at": "05:30"}


def test_several_times_are_sorted_and_repeats_dropped():
    got = missions.check_schedule({"kind": "daily", "at": ["17:30", "05:30", "17:30"]})
    assert got == {"kind": "daily", "at": ["05:30", "17:30"]}


def test_a_list_that_repeats_one_time_is_stored_as_that_time():
    assert missions.check_schedule({"kind": "daily", "at": ["05:30", "5:30"]}) == {"kind": "daily", "at": "05:30"}


@pytest.mark.parametrize("at", [[], ["05:30", "later"], "", None, "25:00"])
def test_a_bad_or_empty_time_is_refused(at):
    with pytest.raises(missions.MissionError):
        missions.check_schedule({"kind": "daily", "at": at})


def test_the_words_list_every_time():
    assert missions.schedule_words({"kind": "daily", "at": "05:30"}) == "every day at 05:30"
    assert missions.schedule_words({"kind": "daily", "at": ["05:30", "17:30"]}) == "every day at 05:30 and 17:30"
    three = {"kind": "daily", "at": ["01:00", "09:00", "17:30"]}
    assert missions.schedule_words(three) == "every day at 01:00, 09:00 and 17:30"


def test_two_times_run_at_each_time_once_a_day():
    s = {"kind": "daily", "at": ["05:30", "17:30"]}
    assert missions.next_time(s, utc(1, 5, 30), utc(1, 6)) == utc(1, 17, 30)
    assert missions.next_time(s, utc(1, 17, 30), utc(1, 18)) == utc(2, 5, 30)
    assert missions.next_time(s, utc(1, 3), utc(1, 4)) == utc(1, 5, 30)


def test_a_stored_single_time_is_unchanged():
    s = {"kind": "daily", "at": "05:30"}
    assert missions.next_time(s, utc(1, 5, 30), utc(1, 6)) == utc(2, 5, 30)
