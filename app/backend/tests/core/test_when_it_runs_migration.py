"""Migration 0200 makes each install's "When it runs" grids from the hours it runs today (docs/PRD.md 25.10). Everything
here is made up."""

import importlib.util

import sqlalchemy as sa

from app import db
from app.jobsearch.profile.schema import RUN_MISSIONS, WEEKDAYS, Settings

_path = db.BACKEND_DIR / "migrations" / "versions" / "0200_when_it_runs_grid.py"
_spec = importlib.util.spec_from_file_location("migration_0200", _path)
m = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(m)


def _bind():
    engine = sa.create_engine("sqlite://")
    meta = sa.MetaData()
    versions = sa.Table("profile_versions", meta, sa.Column("id", sa.Integer, primary_key=True),
                        sa.Column("owner", sa.String), sa.Column("kind", sa.String), sa.Column("data", sa.JSON))
    notices = sa.Table("notifications", meta, sa.Column("id", sa.Uuid, primary_key=True),
                       sa.Column("owner", sa.String), sa.Column("key", sa.String), sa.Column("kind", sa.String),
                       sa.Column("title", sa.String), sa.Column("body", sa.Text), sa.Column("level", sa.String),
                       sa.Column("created_at", sa.DateTime))
    meta.create_all(engine)
    return engine, versions, notices


def _data(conn, table, row_id):
    return conn.execute(sa.select(table.c.data).where(table.c.id == row_id)).scalar_one()


def _ticked(grid):
    return {d: h for d, h in grid.items() if h}


def _run(old: dict) -> dict:
    engine, versions, _ = _bind()
    with engine.begin() as conn:
        conn.execute(sa.insert(versions), [{"id": 1, "owner": "o", "kind": "settings", "data": old}])
        m.convert(conn)
        return _data(conn, versions, 1)["run_hours"]


def test_the_default_window_and_every_day_become_one_to_seven_every_day_for_the_searching_missions():
    grids = _run({"off_hours_start": "01:00", "off_hours_end": "07:00"})
    for mission in ("read_boards", "scout_boards", "read_browser"):
        assert grids[mission] == {d: [1, 2, 3, 4, 5, 6] for d in WEEKDAYS}


def test_a_version_with_neither_old_field_gets_the_default_hours():
    assert _run({}) == {**_run({"off_hours_start": "01:00"})}
    assert _run({})["read_boards"] == {d: [1, 2, 3, 4, 5, 6] for d in WEEKDAYS}


def test_a_night_that_starts_before_noon_belongs_to_the_evening_before_so_monday_to_friday_runs_tuesday_to_saturday():
    weekdays = ["mon", "tue", "wed", "thu", "fri"]
    grids = _run({"off_hours_start": "01:00", "off_hours_end": "07:00", "search_days": weekdays})
    assert _ticked(grids["read_boards"]) == {d: [1, 2, 3, 4, 5, 6] for d in ("tue", "wed", "thu", "fri", "sat")}
    assert grids["scout_boards"] == grids["read_browser"] == grids["read_boards"]


def test_a_sunday_night_runs_on_monday_morning_the_week_wrapping():
    grids = _run({"off_hours_start": "01:00", "off_hours_end": "07:00", "search_days": ["sun"]})
    assert _ticked(grids["read_boards"]) == {"mon": [1, 2, 3, 4, 5, 6]}


def test_a_window_from_noon_on_is_the_start_days_and_one_that_runs_past_midnight_is_two_days():
    evening = _run({"off_hours_start": "20:00", "off_hours_end": "23:00", "search_days": ["fri"]})
    assert _ticked(evening["read_boards"]) == {"fri": [20, 21, 22]}
    over = _run({"off_hours_start": "22:00", "off_hours_end": "02:00", "search_days": ["fri"]})
    assert _ticked(over["read_boards"]) == {"fri": [22, 23], "sat": [0, 1]}
    early = _run({"off_hours_start": "06:00", "off_hours_end": "02:00", "search_days": ["fri"]})
    assert _ticked(early["read_boards"]) == {"sat": list(range(6, 24)), "sun": [0, 1]}, "Friday's night is Saturday's"


def test_an_hour_is_in_when_its_start_is_inside_the_window_and_the_same_start_and_end_is_every_hour():
    half = _run({"off_hours_start": "01:30", "off_hours_end": "06:30", "search_days": ["mon"]})
    assert _ticked(half["read_boards"]) == {"tue": [2, 3, 4, 5, 6]}
    everyday = _run({"off_hours_start": "00:00", "off_hours_end": "00:00", "search_days": ["wed", "thu"]})
    assert _ticked(everyday["read_boards"]) == {"wed": list(range(24)), "thu": list(range(24))}


def test_no_search_day_is_nothing_ticked_for_the_searching_missions_only():
    grids = _run({"search_days": []})
    for mission in ("read_boards", "scout_boards", "read_browser"):
        assert _ticked(grids[mission]) == {}
    assert _ticked(grids["read_mail"]) != {} and _ticked(grids["research_employers"]) != {}


def test_research_and_analysis_run_every_hour_the_mail_at_five_and_five_pm_and_the_apply_tabs_not_at_all():
    grids = _run({"off_hours_start": "23:00", "off_hours_end": "03:00", "search_days": ["mon"]})
    assert grids["research_employers"] == grids["analyse_finds"] == {d: list(range(24)) for d in WEEKDAYS}
    assert grids["read_mail"] == {d: [5, 17] for d in WEEKDAYS}
    assert grids["open_apply_tabs"] == {d: [] for d in WEEKDAYS}
    assert set(grids) == set(RUN_MISSIONS) - {"followup"}, "0200 is released; Follow up's grid is 0205's"


def test_what_it_writes_is_what_the_settings_read_back_unchanged_and_the_rest_of_the_version_is_kept():
    engine, versions, _ = _bind()
    with engine.begin() as conn:
        conn.execute(sa.insert(versions), [{"id": 1, "owner": "o", "kind": "settings",
                                            "data": {"off_hours_start": "02:00", "off_hours_end": "05:00",
                                                     "search_days": ["tue"], "active_sessions": 3}}])
        m.convert(conn)
        data = _data(conn, versions, 1)
    assert data["active_sessions"] == 3 and data["off_hours_start"] == "02:00", "the old fields stay"
    read = Settings.model_validate(data).run_hours
    assert {k: v for k, v in read.items() if k != "followup"} == data["run_hours"]
    assert read["followup"] == data["run_hours"]["read_browser"], "no Follow up grid: it reads as the browser's"


def test_only_settings_versions_without_a_grid_change_and_a_second_run_changes_nothing():
    engine, versions, notices = _bind()
    mine = {d: [9] for d in WEEKDAYS}
    with engine.begin() as conn:
        conn.execute(sa.insert(versions), [
            {"id": 1, "owner": "a", "kind": "settings", "data": {"off_hours_start": "01:00"}},
            {"id": 2, "owner": "a", "kind": "criteria", "data": {"off_hours_start": "03:00"}},
            {"id": 3, "owner": "b", "kind": "settings", "data": {"run_hours": {"read_boards": mine}}}])
        assert m.convert(conn) == 1
        assert "run_hours" not in _data(conn, versions, 2), "only settings versions"
        assert _data(conn, versions, 3) == {"run_hours": {"read_boards": mine}}, "a grid already saved is kept"
        before = [_data(conn, versions, i) for i in (1, 2, 3)]
        assert m.convert(conn) == 0
        assert [_data(conn, versions, i) for i in (1, 2, 3)] == before


def test_each_owner_with_a_settings_version_is_told_once_and_one_without_is_told_nothing():
    engine, versions, notices = _bind()
    with engine.begin() as conn:
        conn.execute(sa.insert(versions), [
            {"id": 1, "owner": "a", "kind": "settings", "data": {}},
            {"id": 2, "owner": "a", "kind": "settings", "data": {}},
            {"id": 3, "owner": "b", "kind": "criteria", "data": {}}])
        m.convert(conn)
        m.convert(conn)
        rows = conn.execute(sa.select(notices.c.owner, notices.c.key, notices.c.level, notices.c.body)).all()
    assert [(r.owner, r.key, r.level) for r in rows] == [("a", "when-it-runs-grids", "info")]
    assert "5 AM and 5 PM" in rows[0].body and "apply tabs is off" in rows[0].body
