"""Migration 0185: drops `ix_js_raw_postings_owner_source_ext`, a prefix of the unique key that no query used."""

import importlib.util

from sqlalchemy import text

from app import db

_path = db.BACKEND_DIR / "migrations" / "versions" / "0185_drop_raw_postings_owner_source_ext_index.py"
_spec = importlib.util.spec_from_file_location("migration_0185", _path)
m = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(m)

NAME = "ix_js_raw_postings_owner_source_ext"
SQL = "SELECT count(*) FROM sqlite_master WHERE type = 'index' AND name = :name"


async def test_a_fresh_schema_has_no_owner_source_ext_index_on_raw_postings(lite):
    async with lite.connect() as conn:
        assert (await conn.execute(text(SQL), {"name": NAME})).scalar_one() == 0


async def test_the_migration_drops_the_index_from_a_database_that_has_it_and_a_second_run_changes_nothing(lite):
    async with lite.begin() as conn:
        await conn.execute(text(f"CREATE INDEX {NAME} ON js_raw_postings (owner, source_id, ext_id)"))
        assert (await conn.execute(text(SQL), {"name": NAME})).scalar_one() == 1
        await conn.run_sync(lambda c: _run_upgrade(c))
        assert (await conn.execute(text(SQL), {"name": NAME})).scalar_one() == 0
        await conn.run_sync(lambda c: _run_upgrade(c))
        assert (await conn.execute(text(SQL), {"name": NAME})).scalar_one() == 0


def _run_upgrade(conn):
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    with Operations.context(MigrationContext.configure(conn)):
        m.upgrade()
