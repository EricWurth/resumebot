"""Migration 0186: adds the nullable `js_raw_postings.text`, where a new raw row keeps the description once."""

import importlib.util

from sqlalchemy import text

from app import db

_path = db.BACKEND_DIR / "migrations" / "versions" / "0186_raw_postings_text.py"
_spec = importlib.util.spec_from_file_location("migration_0186", _path)
m = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(m)


async def _columns(conn) -> dict:
    rows = (await conn.execute(text("PRAGMA table_info(js_raw_postings)"))).all()
    return {r[1]: r for r in rows}


async def test_a_fresh_schema_has_the_nullable_text_column_on_raw_postings(lite):
    async with lite.connect() as conn:
        column = (await _columns(conn))["text"]
        assert column[2].upper() == "TEXT" and column[3] == 0, "TEXT, nullable"


async def test_the_migration_adds_the_column_keeps_old_rows_null_and_a_second_run_changes_nothing(lite):
    async with lite.begin() as conn:
        await conn.execute(text("ALTER TABLE js_raw_postings DROP COLUMN text"))
        assert "text" not in await _columns(conn)
        await conn.execute(text(
            "INSERT INTO js_raw_postings (id, owner, source_id, reader, kind, ext_id, fetched_at, body, body_sha256, "
            "body_bytes, parsed, no_raw) VALUES ('11111111111111111111111111111111', 'o', "
            "'22222222222222222222222222222222', 'r', 'item', 'e', '2026-01-01', x'00', 'h', 1, '{}', 0)"))
        await conn.run_sync(lambda c: _run_upgrade(c))
        await conn.run_sync(lambda c: _run_upgrade(c))
        assert "text" in await _columns(conn)
        assert (await conn.execute(text("SELECT text FROM js_raw_postings"))).scalar_one() is None


def _run_upgrade(conn):
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    with Operations.context(MigrationContext.configure(conn)):
        m.upgrade()
