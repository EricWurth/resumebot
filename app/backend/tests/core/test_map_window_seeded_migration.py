"""Migration 0183 seeds each install's map window from its own off hours. Everything here is made up."""

import importlib.util

import sqlalchemy as sa

from app import db

_path = db.BACKEND_DIR / "migrations" / "versions" / "0183_map_window_seeded.py"
_spec = importlib.util.spec_from_file_location("migration_0183", _path)
m = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(m)


def _bind():
    engine = sa.create_engine("sqlite://")
    meta = sa.MetaData()
    table = sa.Table("profile_versions", meta, sa.Column("id", sa.Integer, primary_key=True),
                     sa.Column("kind", sa.String), sa.Column("data", sa.JSON))
    meta.create_all(engine)
    return engine, table


def _data(conn, table, row_id):
    return conn.execute(sa.select(table.c.data).where(table.c.id == row_id)).scalar_one()


def test_the_window_starts_an_hour_before_each_installs_own_off_hours_and_runs_two_hours():
    engine, table = _bind()
    with engine.begin() as conn:
        conn.execute(sa.insert(table), [
            {"id": 1, "kind": "settings", "data": {"off_hours_start": "01:00"}},
            {"id": 2, "kind": "settings", "data": {"off_hours_start": "22:30"}},
            {"id": 3, "kind": "settings", "data": {"off_hours_start": "00:15"}},
            {"id": 4, "kind": "settings", "data": {}},
            {"id": 5, "kind": "criteria", "data": {"off_hours_start": "03:00"}}])
        assert m.seed(conn) == 4
        assert (_data(conn, table, 1)["map_window_start"], _data(conn, table, 1)["map_window_hours"]) == ("00:00", 2)
        assert _data(conn, table, 2)["map_window_start"] == "21:30"
        assert _data(conn, table, 3)["map_window_start"] == "23:15", "midnight wraps"
        assert _data(conn, table, 4)["map_window_start"] == "00:00", "no off hours saved: the default's"
        assert "map_window_start" not in _data(conn, table, 5), "only settings versions"
        assert _data(conn, table, 1)["off_hours_start"] == "01:00", "the rest of the document is kept"


def test_a_window_already_saved_is_never_changed_and_a_second_run_changes_nothing():
    engine, table = _bind()
    with engine.begin() as conn:
        conn.execute(sa.insert(table), [
            {"id": 1, "kind": "settings", "data": {"off_hours_start": "01:00", "map_window_start": "12:00",
                                                   "map_window_hours": 2}},
            {"id": 2, "kind": "settings", "data": {"off_hours_start": "04:00"}}])
        assert m.seed(conn) == 1
        assert _data(conn, table, 1)["map_window_start"] == "12:00"
        assert m.seed(conn) == 0
