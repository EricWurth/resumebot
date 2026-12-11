"""The night is the off hours, divided across the sites, in a new order each night (the owner, 2026-11-24: "Why is there
a 60 minute per site limit? I didn't set that. Actually windows are gone for claude. Expand the window from 1 to 7am. We
spend as much time as we need - but we need to divide up the work over the 6 hour window", and the order of boards and
reads must be random). Made-up sites; the clock is replaced and every draw is seeded."""

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.jobsearch.browser import pace, takeable
from app.jobsearch.fetch import groups
from app.jobsearch.missions import boards_night
from app.jobsearch.postings import site_reads
from app.jobsearch.profile import schema
from app.jobsearch.work import hours
from app.timeutil import owner_zone

SETTINGS = schema.Settings()
WINDOW = 6 * 3600.0


def _at(hour: int, minute: int = 0) -> datetime:
    """A moment on a fixed day in the owner's own zone, as UTC."""
    return datetime(2026, 11, 24, hour, minute, tzinfo=owner_zone()).astimezone(UTC)


def _night(monkeypatch, clock: list[float], window: float = WINDOW) -> groups.Night:
    monkeypatch.setattr(groups, "now", lambda: clock[0])
    return groups.Night("2026-11-24", window_seconds=window)


def test_the_read_ends_with_its_block_and_has_no_limit_of_its_own():
    assert boards_night.read_ends(SETTINGS, _at(1, 30)) == _at(7)
    assert boards_night.read_ends(SETTINGS, _at(1, 0)) == _at(7)


def test_a_read_begun_by_hand_between_blocks_is_given_the_next_blocks_length():
    assert boards_night.read_ends(SETTINGS, _at(13)) == _at(13) + timedelta(hours=6)
    every_hour = schema.Settings(run_hours={m: schema.grid_of(range(24)) for m in schema.RUN_MISSIONS})
    assert boards_night.read_ends(every_hour, _at(13)) == hours.day_end(hours.day_of(_at(13)))


def test_a_run_still_going_is_lost_after_the_end_of_its_night_and_the_grace_not_after_a_fixed_limit():
    began = _at(1, 5)
    assert boards_night.lost_after(SETTINGS, began) == _at(7) + timedelta(minutes=SETTINGS.board_read_grace_minutes)


def test_settings_saved_with_the_retired_limits_still_load_and_leave_them_out():
    saved = schema.Settings.model_validate({"site_read_minutes": 60, "board_read_minutes": 180,
                                            "map_window_start": "00:00", "map_window_hours": 2, "avoid_peak": True})
    dumped = saved.model_dump()
    assert not {"site_read_minutes", "board_read_minutes", "map_window_start", "map_window_hours"} & dumped.keys()
    assert saved.avoid_peak is True, "a version saved with the peak hours avoided keeps it"


def test_a_new_install_does_not_avoid_claudes_peak_hours():
    assert schema.Settings().avoid_peak is False


def test_the_page_read_has_no_minutes_of_its_own():
    assert site_reads._page_limits(schema.Settings(site_read_pages=7)) == {"most_pages": 7}


def test_a_site_is_given_its_share_of_the_night_by_what_last_nights_read_took_not_sixty_minutes(monkeypatch):
    clock = [0.0]
    night = _night(monkeypatch, clock)
    night.last_by_group.update({"a.test": 30, "b.test": 10})
    night.sites_in.update({"a.test": 1, "b.test": 1})
    night.add("a", "a.test", "page")
    night.add("b", "b.test", "page")
    assert night.seconds_for("a") == pytest.approx(WINDOW * 0.75)
    assert night.seconds_for("b") == pytest.approx(WINDOW * 0.25)
    assert night.seconds_for("a") > 3600, "no fixed limit in minutes"


def test_a_site_not_read_before_counts_a_few_pages(monkeypatch):
    night = _night(monkeypatch, [0.0])
    night.add("a", "a.test", "page")
    night.add("b", "b.test", "page")
    assert night.seconds_for("a") == pytest.approx(WINDOW / 2)


def test_a_site_that_comes_late_gets_the_time_left_and_a_quick_one_leaves_the_others_more(monkeypatch):
    clock = [0.0]
    night = _night(monkeypatch, clock)
    for name in ("a", "b", "c"):
        night.add(name, f"{name}.test", "page")
    assert night.seconds_for("a") == pytest.approx(WINDOW / 3)
    clock[0] = 600.0  # the first site took ten minutes, far under its share
    night.done("a")
    assert night.seconds_for("b") == pytest.approx((WINDOW - 600.0) / 2)
    clock[0] = WINDOW - 100.0  # the last site comes late
    night.done("b")
    assert night.seconds_for("c") == pytest.approx(100.0)


def test_a_site_the_night_has_no_time_for_is_given_none(monkeypatch):
    clock = [0.0]
    night = _night(monkeypatch, clock)
    night.add("a", "a.test", "page")
    clock[0] = WINDOW + 5
    assert night.seconds_for("a") == 0.0


def test_other_lanes_do_not_share_the_browsers_time(monkeypatch):
    night = _night(monkeypatch, [0.0])
    night.add("a", "a.test", "page")
    night.add("x", "sysx", "sysx")  # a job system's group reads beside the browser, not in its turn
    assert night.seconds_for("a") == pytest.approx(WINDOW)


def test_a_try_by_hand_has_no_plan():
    one = groups.Night("k", window_seconds=None)
    one.add("a", "a.test", "page")
    assert one.seconds_for("a") is None


def test_the_groups_begin_in_an_order_drawn_anew_each_night_and_the_same_all_night():
    names = [f"g{i}.test" for i in range(12)]
    first = groups.Night("2026-11-24").sequence(names)
    assert first == groups.Night("2026-11-24").sequence(names), "the same within one night"
    assert first != groups.Night("2026-11-25").sequence(names), "another night, another order"
    assert first != sorted(names), "not alphabetical"
    assert sorted(first) == sorted(names)


def test_the_groups_with_something_left_unread_begin_first():
    names = [f"g{i}.test" for i in range(12)]
    got = groups.Night("2026-11-24").sequence(names, lambda g: g in ("g3.test", "g9.test"))
    assert set(got[:2]) == {"g3.test", "g9.test"}


def _row(priority: int = 1, kind: str = pace.READ, age_hours: int = 0):
    return SimpleNamespace(id=uuid.uuid4(), kind=kind, priority=priority,
                           order_at=datetime(2026, 11, 20, tzinfo=UTC) - timedelta(hours=age_hours),
                           created_at=datetime(2026, 11, 20, tzinfo=UTC))


def test_the_browser_queue_order_within_a_kind_is_not_youngest_first_and_changes_with_the_night():
    rows = [_row(age_hours=i) for i in range(30)]  # row 0 is the youngest
    tonight = sorted(rows, key=lambda r: takeable._order(r, "2026-11-24"))
    assert tonight == sorted(rows, key=lambda r: takeable._order(r, "2026-11-24")), "the same all night"
    assert tonight != rows, "not the youngest first"
    assert tonight != sorted(rows, key=lambda r: takeable._order(r, "2026-11-25")), "new the next night"


def test_what_the_owner_waits_on_still_goes_first_and_the_kinds_keep_their_rank():
    waiting = _row(priority=0)
    backlog = _row(priority=pace.BACKLOG)
    scan = _row(kind=pace.SCAN)
    ordered = sorted([backlog, scan, waiting], key=lambda r: takeable._order(r, "k"))
    assert ordered[0] is waiting and ordered[-1] is backlog or ordered[-1] is scan
