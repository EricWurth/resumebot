"""The clock of "When it runs" (docs/PRD.md 25.10): each mission's 7 x 24 grid of ticked hours in the owner's own zone,
the cell an instant is in, the first ticked instant, blocks and days over daylight saving, the peak mask, and how long
a refusal pauses. Everything here is made up."""

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from app.jobsearch.missions import core as missions
from app.jobsearch.missions import record
from app.jobsearch.profile import schema
from app.jobsearch.profile.schema import (
    CLAUDE_MISSIONS,
    DEFAULT_HOURS,
    RUN_MISSIONS,
    Settings,
    default_run_hours,
    grid_of,
)
from app.jobsearch.work import hours
from app.settings import settings
from tests.support import EVERY_HOUR

NY = ZoneInfo("America/New_York")
BOARDS, SCOUT, MAIL, GO = "read_boards", "scout_boards", "read_mail", "open_apply_tabs"


@pytest.fixture(autouse=True)
def _new_york(monkeypatch):
    monkeypatch.setattr(settings, "timezone", "America/New_York")


def ny(month: int, day: int, hour: int, minute: int = 0, *, year: int = 2026, fold: int = 0) -> datetime:
    """An instant that reads this on a New York clock."""
    return datetime(year, month, day, hour, minute, tzinfo=NY, fold=fold).astimezone(UTC)


def only(mission: str, grid: dict[str, list[int]], **more) -> Settings:
    """Settings whose one mission has this grid (a weekday left out has no hour) and every other its default."""
    return Settings(run_hours={mission: {d: grid.get(d, []) for d in schema.WEEKDAYS}}, **more)


# Monday 12 October 2026 is a Monday (daylight time in New York and Los Angeles both).
MON = (10, 12)


def test_every_mission_has_a_grid_that_is_what_it_does_today():
    s = Settings()
    assert tuple(s.run_hours) == RUN_MISSIONS
    for mission in (BOARDS, SCOUT, "read_browser"):
        assert s.run_hours[mission] == grid_of(range(1, 7)), "1 to 7 AM, every day"
    assert s.run_hours["research_employers"] == s.run_hours["analyse_finds"] == grid_of(range(24))
    assert s.run_hours[MAIL] == grid_of([5, 17])
    assert s.run_hours[GO] == grid_of([]), "the apply tabs start off"
    assert s.run_hours == default_run_hours() and set(DEFAULT_HOURS) == set(RUN_MISSIONS)


def test_a_grid_left_out_or_that_is_no_grid_reads_as_its_default_and_a_bad_hour_is_dropped():
    s = Settings(run_hours={BOARDS: "yes", SCOUT: {"mon": [9, 9, 30, -1, True, "3", 4.5, 10], "tue": "all", "x": [1]},
                            "not_a_mission": {"mon": [1]}})
    assert s.run_hours[BOARDS] == default_run_hours()[BOARDS]
    assert s.run_hours[SCOUT]["mon"] == [9, 10] and s.run_hours[SCOUT]["tue"] == []
    assert "not_a_mission" not in s.run_hours and s.run_hours[MAIL] == grid_of([5, 17])
    assert Settings(run_hours="nothing").run_hours == default_run_hours()


def test_follow_up_has_its_own_grid_one_to_seven_am_for_a_new_install_and_joins_the_searching_missions():
    s = Settings()
    assert s.run_hours["followup"] == grid_of(range(1, 7)), "1 to 7 AM, every day"
    assert "followup" in RUN_MISSIONS and "followup" in schema.NETWORK_MISSIONS and "followup" in hours.DAY
    assert "followup" not in CLAUDE_MISSIONS, "the code-only part of the queue needs no Claude and no peak mask"


def test_a_stored_version_without_a_follow_up_grid_reads_it_as_the_grid_of_read_in_your_browser():
    s = Settings(run_hours={"read_browser": {"mon": [8, 9]}})
    assert s.run_hours["followup"] == s.run_hours["read_browser"] and s.run_hours["followup"]["mon"] == [8, 9]
    own = Settings(run_hours={"read_browser": {"mon": [8]}, "followup": {"mon": [2]}})
    assert own.run_hours["followup"]["mon"] == [2], "a grid the owner saved is kept"


def test_the_day_and_the_backup_trigger_follow_a_follow_up_hour_when_no_other_searching_grid_ticks_it():
    s = Settings(run_hours={BOARDS: {}, SCOUT: {}, "read_browser": {}, "followup": {"mon": [3]}})
    assert hours.in_ticked(s, hours.DAY, ny(*MON, 3, 5)) and not hours.in_ticked(s, hours.DAY, ny(*MON, 4, 5))
    assert hours.next_ticked(s, hours.DAY, ny(*MON, 0, 0)) == ny(*MON, 3, 0)


def test_the_lists_of_missions_agree_with_the_missions():
    assert set(RUN_MISSIONS) == set(record.KINDS) - {record.SWEEP}, "the sweep is housekeeping: no grid"
    assert {k for k in record.KINDS if missions.kind_of(k).needs_claude} == set(CLAUDE_MISSIONS)
    assert set(hours.DAY) <= set(RUN_MISSIONS) and set(CLAUDE_MISSIONS) <= set(RUN_MISSIONS)


def test_a_cell_is_the_hour_the_owners_clock_reads_and_an_empty_grid_never_runs():
    s = only(BOARDS, {"mon": [9, 10]})
    assert hours.in_ticked(s, BOARDS, ny(*MON, 9, 0)) and hours.in_ticked(s, BOARDS, ny(*MON, 10, 59))
    assert not hours.in_ticked(s, BOARDS, ny(*MON, 11, 0)) and not hours.in_ticked(s, BOARDS, ny(*MON, 8, 59))
    assert not hours.in_ticked(s, BOARDS, ny(MON[0], MON[1] + 1, 9, 0)), "Tuesday has none"
    empty = only(BOARDS, {})
    assert not any(hours.in_ticked(empty, BOARDS, ny(10, 12, h)) for h in range(24))
    assert hours.next_ticked(empty, BOARDS, ny(*MON, 12)) is None


def test_the_first_ticked_instant_is_now_inside_an_hour_and_the_top_of_the_next_outside_one():
    s = only(BOARDS, {"mon": [9], "wed": [14, 15]})
    inside = ny(*MON, 9, 17)
    assert hours.next_ticked(s, BOARDS, inside) == inside
    assert hours.next_ticked(s, BOARDS, ny(*MON, 9, 59)) == ny(*MON, 9, 59)
    assert hours.next_ticked(s, BOARDS, ny(*MON, 10, 0)) == ny(10, 14, 14, 0), "Wednesday 2 PM"
    assert hours.next_ticked(s, BOARDS, ny(10, 14, 15, 30)) == ny(10, 14, 15, 30)
    assert hours.next_ticked(s, BOARDS, ny(10, 14, 16, 0)) == ny(10, 19, 9, 0), "a week on: next Monday 9 AM"


def test_a_block_runs_on_across_midnight_and_from_sunday_into_monday():
    s = only(BOARDS, {"sun": [22, 23], "mon": [0, 1], "tue": [12]})
    sunday_night = ny(10, 11, 23, 30)
    assert hours.block_began(s, BOARDS, sunday_night) == ny(10, 11, 22, 0)
    assert hours.block_ends(s, BOARDS, sunday_night) == ny(10, 12, 2, 0)
    assert hours.block_began(s, BOARDS, ny(10, 12, 0, 30)) == ny(10, 11, 22, 0), "Monday 0:30 is the same block"
    assert hours.block_began(s, BOARDS, ny(10, 12, 3)) is None and hours.block_ends(s, BOARDS, ny(10, 12, 3)) is None
    every = only(BOARDS, {d: list(range(24)) for d in schema.WEEKDAYS})
    noon = ny(10, 12, 3)
    assert hours.block_began(every, BOARDS, noon) is None and hours.block_ends(every, BOARDS, noon) is None


def test_the_day_is_one_calendar_day_and_a_block_over_midnight_is_two_one_in_each_day():
    s = only(BOARDS, {"sun": [22, 23], "mon": [0, 1, 9, 10, 11]})
    sunday, monday = date(2026, 10, 11), date(2026, 10, 12)
    assert hours.day_of(ny(10, 12, 0, 30)) == monday and hours.day_of(ny(10, 11, 23, 59)) == sunday
    assert hours.day_blocks(s, BOARDS, sunday) == [(ny(10, 11, 22), ny(10, 12, 0))]
    assert hours.day_blocks(s, BOARDS, monday) == [(ny(10, 12, 0), ny(10, 12, 2)), (ny(10, 12, 9), ny(10, 12, 12))]
    assert hours.ticked_in_day(s, BOARDS, monday) == 5 * 3600
    assert hours.first_ticked_of_day(s, BOARDS, monday) == ny(10, 12, 0)
    assert hours.last_block_end(s, BOARDS, monday) == ny(10, 12, 12)
    assert hours.last_block_end(s, BOARDS, sunday) == ny(10, 12, 0), "midnight when the block runs on past it"
    assert hours.last_block_end(s, BOARDS, date(2026, 10, 13)) is None
    assert hours.ticked_left_today(s, BOARDS, ny(10, 12, 10, 30)) == 3600 + 1800
    assert hours.ticked_seconds(s, BOARDS, ny(10, 11, 23, 30), ny(10, 12, 9, 30)) == 1800 + 7200 + 1800


def test_the_hour_spring_forward_skips_is_not_run_and_the_day_is_23_hours():
    sunday = date(2026, 3, 8)  # New York's clocks go from 2:00 to 3:00
    s = only(BOARDS, {"sun": [1, 2, 3]})
    assert hours.in_ticked(s, BOARDS, ny(3, 8, 1, 30)) and hours.in_ticked(s, BOARDS, ny(3, 8, 3, 30))
    ticked = [hours.in_ticked(s, BOARDS, ny(3, 8, 1) + timedelta(minutes=30 * i)) for i in range(8)]
    assert ticked == [True] * 4 + [False] * 4, "1:00 to 2:00 is the first hour, then 3:00 to 4:00 (2:00 never reads)"
    assert hours.ticked_in_day(s, BOARDS, sunday) == 2 * 3600, "hour 2 does not exist: only 1 and 3"
    full = only(BOARDS, {"sun": list(range(24))})
    assert hours.ticked_in_day(full, BOARDS, sunday) == 23 * 3600
    assert hours.day_end(sunday) - hours.day_start(sunday) == timedelta(hours=23)


def test_the_hour_fall_back_repeats_runs_twice_and_the_day_is_25_hours():
    sunday = date(2026, 11, 1)  # New York's clocks go from 2:00 back to 1:00
    s = only(BOARDS, {"sun": [1]})
    first, second = ny(11, 1, 1, 30, fold=0), ny(11, 1, 1, 30, fold=1)
    assert second - first == timedelta(hours=1)
    assert hours.in_ticked(s, BOARDS, first) and hours.in_ticked(s, BOARDS, second)
    assert hours.ticked_in_day(s, BOARDS, sunday) == 2 * 3600, "both passes through the hour"
    assert hours.block_began(s, BOARDS, second) == hours.cell_start(first), "the two passes are one block"
    assert hours.block_ends(s, BOARDS, first) == hours.cell_start(first) + timedelta(hours=2)
    full = only(BOARDS, {"sun": list(range(24))})
    assert hours.ticked_in_day(full, BOARDS, sunday) == 25 * 3600
    assert hours.next_ticked(s, BOARDS, ny(11, 1, 1, 59, fold=0) + timedelta(minutes=1)) == second.replace(minute=0)


def test_several_missions_make_a_union_a_cell_counts_when_any_ticks_it():
    s = Settings(run_hours={BOARDS: {"mon": [1]}, SCOUT: {"mon": [3]}, "read_browser": {}, "research_employers": {}})
    assert hours.in_ticked(s, hours.DAY, ny(*MON, 1, 5)) and hours.in_ticked(s, hours.DAY, ny(*MON, 3, 5))
    assert not hours.in_ticked(s, hours.DAY, ny(*MON, 2, 5))
    assert hours.next_ticked(s, hours.DAY, ny(*MON, 1, 30)) == ny(*MON, 1, 30)
    assert hours.next_ticked(s, hours.DAY, ny(*MON, 2, 0)) == ny(*MON, 3, 0)


def test_the_peak_cells_are_the_hours_that_overlap_the_pacific_window_on_weekdays_only():
    s = Settings()
    grid = hours.peak_grid(s, date(2026, 10, 14))
    assert grid["mon"] == grid["fri"] == [8, 9, 10, 11, 12, 13], "5 to 11 AM Pacific is 8 to 2 PM in New York"
    assert grid["sat"] == [] and grid["sun"] == []
    odd = Settings(peak_start="05:30", peak_end="11:30")
    assert hours.peak_grid(odd, date(2026, 10, 14))["tue"] == [8, 9, 10, 11, 12, 13, 14], "a cell touched counts"
    assert hours.is_peak_cell(s, ny(*MON, 8)) and not hours.is_peak_cell(s, ny(*MON, 14))
    assert not hours.is_peak_cell(s, ny(*MON, 7))


def test_the_two_zones_change_clocks_on_different_days_and_the_peak_cells_move_that_week(monkeypatch):
    monkeypatch.setattr(settings, "timezone", "Europe/London")
    s = Settings()
    # Los Angeles is on daylight time from 8 March, London from 29 March: 5 to 11 AM Pacific is 12 to 6 PM there,
    # then 1 to 7.
    assert hours.peak_grid(s, date(2026, 3, 17))["tue"] == [12, 13, 14, 15, 16, 17]
    assert hours.peak_grid(s, date(2026, 4, 7))["tue"] == [13, 14, 15, 16, 17, 18]


def test_the_peak_mask_holds_only_the_missions_that_need_claude_and_only_while_the_box_is_checked():
    grid = {"mon": [7, 8, 9, 13, 14, 15]}
    on = Settings(avoid_peak=True, run_hours={SCOUT: {d: grid.get(d, []) for d in schema.WEEKDAYS},
                                             BOARDS: {d: grid.get(d, []) for d in schema.WEEKDAYS}})
    assert hours.in_ticked(on, SCOUT, ny(*MON, 7, 30)) and not hours.in_ticked(on, SCOUT, ny(*MON, 8, 30))
    assert not hours.in_ticked(on, SCOUT, ny(*MON, 13, 30)) and hours.in_ticked(on, SCOUT, ny(*MON, 14, 30))
    assert hours.in_ticked(on, BOARDS, ny(*MON, 8, 30)), "reading boards needs no Claude: never masked"
    assert hours.next_ticked(on, SCOUT, ny(*MON, 8, 0)) == ny(*MON, 14, 0)
    off = Settings(avoid_peak=False, run_hours=on.run_hours)
    assert hours.in_ticked(off, SCOUT, ny(*MON, 8, 30)), "the tick was kept and runs again when the box is unchecked"
    assert on.run_hours[SCOUT]["mon"] == grid["mon"], "stored as the owner left it"
    # the union holds a cell the browser-reading and scouting masks hide only when no mission without Claude ticks it
    assert hours.in_ticked(on, (SCOUT, BOARDS), ny(*MON, 8, 30))


def test_a_refusal_pauses_a_day_then_waits_for_the_first_ticked_instant_and_an_added_site_two_days():
    s = only(BOARDS, {"mon": [9, 10], "wed": [9]})
    now = ny(*MON, 9, 5)
    assert hours.refusal_until(s, BOARDS, now) == ny(10, 14, 9, 0), "Tuesday 9:05 is no tick: Wednesday 9 AM"
    assert hours.added_until(s, BOARDS, now) == ny(10, 14, 9, 5), "two days on is inside Wednesday's 9 o'clock hour"
    later = only(BOARDS, {"mon": [9, 10], "wed": [8]})
    assert hours.added_until(later, BOARDS, now) == ny(10, 19, 9, 0), "Wednesday 9:05 is no tick: next Monday 9 AM"
    all_day = only(BOARDS, {d: list(range(24)) for d in schema.WEEKDAYS})
    assert hours.refusal_until(all_day, BOARDS, now) == now + timedelta(days=1), "every hour ticked: exactly a day"
    assert hours.added_until(all_day, BOARDS, now) == now + timedelta(days=2)
    empty = only(BOARDS, {})
    assert hours.refusal_until(empty, BOARDS, now) == now + timedelta(days=1)
    assert hours.added_until(empty, BOARDS, now) == now + timedelta(days=2)


def test_a_second_failure_or_a_site_that_is_down_waits_for_the_first_ticked_hour_on_a_later_day():
    s = only(BOARDS, {"mon": [9, 10, 22], "tue": [3]})
    assert hours.later_day_tick(s, BOARDS, ny(*MON, 9, 5)) == ny(10, 13, 3, 0), "Tuesday 3 AM, not Monday 10 PM"
    assert hours.later_day_tick(only(BOARDS, {}), BOARDS, ny(*MON, 9, 5)) == ny(10, 13, 0, 0)


def test_the_every_hour_helper_ticks_all_168_cells_of_every_mission():
    s = Settings(**EVERY_HOUR)
    assert all(sum(len(h) for h in s.run_hours[m].values()) == 168 for m in RUN_MISSIONS)
    assert hours.in_ticked(s, GO, ny(*MON, 3)) and hours.ticked_in_day(s, GO, date(2026, 10, 12)) == 24 * 3600
