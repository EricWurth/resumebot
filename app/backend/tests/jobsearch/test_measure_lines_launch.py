"""The `launch` measure parts (docs/PRD.md path 50.5; G14, G15), built from fixture doors in the real shapes.
Everything is made up."""

from datetime import date, datetime

from app.jobsearch import figures
from app.jobsearch.figures.lines import launch

DAY = date(2026, 12, 2)
T = datetime(2026, 12, 2)


def _run(**over):
    row = {"pressed_at": "2026-12-02T08:02:00+00:00", "tabs": 5, "taken": 6, "packets": 4, "cents_per_tab": 8.0,
           "closed_reasons": {"the posting is gone": 2}, "queue_wait_min": 3.0, "work_min": 9.0}
    row.update(over)
    return row


async def _build(monkeypatch, doors):
    async def fake(names, session, owner, day, start, end):
        assert tuple(names) == ("launch", "owner_waits")
        return doors

    monkeypatch.setattr(figures, "door_of", fake)
    return await launch.build(None, "o", DAY, T, T)


async def test_the_last_run_says_its_tabs_roles_cost_and_closed_reasons(monkeypatch):
    run = _run()
    got = await _build(monkeypatch, {"launch": {"runs": [run], "last": run}})
    assert got["last"] == {"at": "2026-12-02T08:02:00+00:00", "tabs": 5, "roles": 6, "cents_per_tab": 8.0,
                           "closed_at_check": [{"reason": "the posting is gone", "n": 2}]}
    assert got["waits"] is None


async def test_a_run_with_no_packets_has_no_cost_and_no_closed_roles(monkeypatch):
    run = _run(cents_per_tab=None, closed_reasons={})
    got = await _build(monkeypatch, {"launch": {"runs": [run], "last": run}})
    assert got["last"]["cents_per_tab"] is None and got["last"]["closed_at_check"] == []


async def test_waits_give_minutes_to_text_and_score_and_the_check_median(monkeypatch):
    doors = {"owner_waits": {"added_job": {"n": 2, "median_minutes_to_text": 20.0, "median_minutes_to_score": 35.0},
                             "parse_click_seconds": {"median": 4.0, "max": 9.0, "n": 3},
                             "check_click_seconds": {"median": 40.0, "max": 70.0, "n": 2}, "asks": {}}}
    got = await _build(monkeypatch, doors)
    assert got["last"] is None
    assert got["waits"] == {"added_job_minutes_to_text": 20.0, "added_job_minutes_to_score": 35.0, "n": 2,
                            "check_click_seconds": 40.0}


async def test_added_jobs_without_a_score_yet_keep_the_text_wait_only(monkeypatch):
    got = await _build(monkeypatch, {"owner_waits": {"added_job": {"n": 1, "median_minutes_to_text": 20.0}}})
    assert got["waits"]["added_job_minutes_to_score"] is None and got["waits"]["check_click_seconds"] is None


async def test_no_runs_and_no_owner_activity_give_null_parts(monkeypatch):
    assert await _build(monkeypatch, {}) == {"last": None, "waits": None}
