"""Migration 0206 adds `proc_versions.archived_at` (found 2026-12-03, night study) and writes no value: which stored
versions no longer load is the process engine's to say. Everything here is made up."""

import importlib.util

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

from app import db

_path = db.BACKEND_DIR / "migrations" / "versions" / "0206_archive_dead_process_versions.py"
_spec = importlib.util.spec_from_file_location("migration_0206", _path)
m = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(m)


def _upgrade(conn):
    with Operations.context(MigrationContext.configure(conn)):
        m.upgrade()


def _columns(conn):
    return {c["name"] for c in sa.inspect(conn).get_columns("proc_versions")}


def test_the_revision_follows_the_head_and_is_one_forward_step():
    assert (m.revision, m.down_revision) == ("0206", "0205")


def test_it_adds_the_column_empty_for_every_row_and_runs_twice_without_harm():
    engine = sa.create_engine("sqlite://")
    meta = sa.MetaData()
    sa.Table("proc_versions", meta, sa.Column("id", sa.Integer, primary_key=True), sa.Column("number", sa.Integer))
    meta.create_all(engine)
    with engine.begin() as conn:
        conn.execute(sa.text("INSERT INTO proc_versions (id, number) VALUES (1, 1), (2, 2)"))
        _upgrade(conn)
        _upgrade(conn)
        assert "archived_at" in _columns(conn)
        assert conn.execute(sa.text("SELECT count(*) FROM proc_versions WHERE archived_at IS NOT NULL")).scalar() == 0
        assert conn.execute(sa.text("SELECT count(*) FROM proc_versions")).scalar() == 2
