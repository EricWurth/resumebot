"""Migration 0205 gives each install a Follow up grid (docs/PRD.md 25.10, the owner, 2026-12-03: "yes to the split"):
the cells its Read in your browser grid has, else 1 to 7 AM every day, and says so once. Everything here is made up."""

import importlib.util

import sqlalchemy as sa

from app import db
from app.jobsearch.profile.schema import WEEKDAYS, Settings

_path = db.BACKEND_DIR / "migrations" / "versions" / "0205_followup_grid.py"
_spec = importlib.util.spec_from_file_location("migration_0205", _path)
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


def test_the_revision_follows_the_head_and_is_one_forward_step():
    assert (m.revision, m.down_revision) == ("0205", "0204")


def test_a_version_with_a_browser_grid_gets_the_same_cells_for_follow_up():
    engine, versions, _ = _bind()
    mine = {d: [8, 9] if d == "mon" else [] for d in WEEKDAYS}
    with engine.begin() as conn:
        conn.execute(sa.insert(versions), [{"id": 1, "owner": "o", "kind": "settings",
                                            "data": {"run_hours": {"read_browser": mine, "read_boards": {}}}}])
        assert m.convert(conn) == 1
        data = _data(conn, versions, 1)
    assert data["run_hours"]["followup"] == mine
    assert data["run_hours"]["read_browser"] == mine and data["run_hours"]["read_boards"] == {}, "the rest is kept"
    assert Settings.model_validate(data).run_hours["followup"] == mine


def test_a_version_with_no_browser_grid_gets_one_to_seven_am_every_day():
    engine, versions, _ = _bind()
    with engine.begin() as conn:
        conn.execute(sa.insert(versions), [
            {"id": 1, "owner": "o", "kind": "settings", "data": {"run_hours": {"read_boards": {}}}},
            {"id": 2, "owner": "o", "kind": "settings", "data": {"run_hours": {"read_browser": "nothing"}}}])
        m.convert(conn)
        got = [_data(conn, versions, i)["run_hours"]["followup"] for i in (1, 2)]
    assert got == [{d: [1, 2, 3, 4, 5, 6] for d in WEEKDAYS}] * 2


def test_a_version_with_the_grid_or_no_run_hours_or_not_settings_is_untouched_and_a_rerun_changes_nothing():
    engine, versions, _ = _bind()
    own = {d: [4] for d in WEEKDAYS}
    with engine.begin() as conn:
        conn.execute(sa.insert(versions), [
            {"id": 1, "owner": "a", "kind": "settings", "data": {"run_hours": {"followup": own}}},
            {"id": 2, "owner": "a", "kind": "settings", "data": {"active_sessions": 2}},
            {"id": 3, "owner": "a", "kind": "criteria", "data": {"run_hours": {}}},
            {"id": 4, "owner": "b", "kind": "settings", "data": {"run_hours": {"read_browser": own}}}])
        assert m.convert(conn) == 1, "only the version with run_hours and no Follow up grid"
        before = [_data(conn, versions, i) for i in (1, 2, 3, 4)]
        assert before[0] == {"run_hours": {"followup": own}} and before[1] == {"active_sessions": 2}
        assert before[2] == {"run_hours": {}}
        assert m.convert(conn) == 0
        assert [_data(conn, versions, i) for i in (1, 2, 3, 4)] == before


def test_each_owner_changed_is_told_once_in_a_notification():
    engine, versions, notices = _bind()
    with engine.begin() as conn:
        conn.execute(sa.insert(versions), [
            {"id": 1, "owner": "a", "kind": "settings", "data": {"run_hours": {}}},
            {"id": 2, "owner": "a", "kind": "settings", "data": {"run_hours": {}}},
            {"id": 3, "owner": "c", "kind": "settings", "data": {"run_hours": {"followup": {}}}}])
        m.convert(conn)
        m.convert(conn)
        rows = conn.execute(sa.select(notices.c.owner, notices.c.key, notices.c.level, notices.c.body)).all()
    assert [(r.owner, r.level) for r in rows] == [("a", "info")]
    assert "Follow up now has its own schedule" in rows[0].body
