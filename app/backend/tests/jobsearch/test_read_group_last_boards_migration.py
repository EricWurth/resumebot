"""Migration 0207 adds `js_read_groups.last_boards` (default 0) and keeps every row. Everything here is made up."""

import importlib.util

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

from app import db

_path = db.BACKEND_DIR / "migrations" / "versions" / "0207_read_group_last_boards.py"
_spec = importlib.util.spec_from_file_location("migration_0207", _path)
m = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(m)


def _upgrade(conn):
    with Operations.context(MigrationContext.configure(conn)):
        m.upgrade()


def test_the_revision_follows_the_head():
    assert (m.revision, m.down_revision) == ("0207", "0206")


def test_it_adds_the_column_at_zero_keeps_the_rows_and_runs_twice_without_harm():
    engine = sa.create_engine("sqlite://")
    meta = sa.MetaData()
    sa.Table("js_read_groups", meta, sa.Column("id", sa.Integer, primary_key=True),
             sa.Column("last_requests", sa.Integer))
    meta.create_all(engine)
    with engine.begin() as conn:
        conn.execute(sa.text("INSERT INTO js_read_groups (id, last_requests) VALUES (1, 50), (2, 7)"))
        _upgrade(conn)
        _upgrade(conn)
        rows = conn.execute(sa.text("SELECT id, last_requests, last_boards FROM js_read_groups ORDER BY id")).all()
    assert [tuple(r) for r in rows] == [(1, 50, 0), (2, 7, 0)]
