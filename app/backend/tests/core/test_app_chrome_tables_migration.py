"""Migration 0194 (the app's Chrome is gone, the owner, 2026-11-24): drops the tab register's table `js_open_tabs` and a
domain's chosen browser, `js_browser_domains.browser`, from a database that has them, and leaves a fresh schema, which
never had them, as it is."""

import importlib.util

from sqlalchemy import text

from app import db

_path = db.BACKEND_DIR / "migrations" / "versions" / "0194_drop_the_app_chrome_tables.py"
_spec = importlib.util.spec_from_file_location("migration_0194", _path)
m = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(m)

TABLE = "SELECT count(*) FROM sqlite_master WHERE type = 'table' AND name = 'js_open_tabs'"
COLUMN = "SELECT count(*) FROM pragma_table_info('js_browser_domains') WHERE name = 'browser'"


def _run_upgrade(conn):
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    with Operations.context(MigrationContext.configure(conn)):
        m.upgrade()


async def test_a_fresh_schema_has_no_tab_register_and_no_chosen_browser(lite):
    async with lite.connect() as conn:
        assert (await conn.execute(text(TABLE))).scalar_one() == 0
        assert (await conn.execute(text(COLUMN))).scalar_one() == 0


async def test_the_migration_runs_on_a_fresh_schema_and_changes_nothing(lite):
    async with lite.begin() as conn:
        await conn.run_sync(_run_upgrade)
        assert (await conn.execute(text(TABLE))).scalar_one() == 0
        assert (await conn.execute(text(COLUMN))).scalar_one() == 0


async def test_the_migration_drops_the_register_and_the_chosen_browser_and_a_second_run_changes_nothing(lite):
    async with lite.begin() as conn:
        await conn.execute(text(
            "CREATE TABLE js_open_tabs (target_id VARCHAR(80) PRIMARY KEY, owner VARCHAR(80) NOT NULL)"))
        await conn.execute(text("ALTER TABLE js_browser_domains ADD COLUMN browser VARCHAR(10)"))
        await conn.execute(text(
            "INSERT INTO js_browser_domains (id, owner, domain, blocks, browser) "
            "VALUES ('b1', 'o', 'careers.example.test', 0, 'camoufox')"))
        assert (await conn.execute(text(TABLE))).scalar_one() == 1
        assert (await conn.execute(text(COLUMN))).scalar_one() == 1
        await conn.run_sync(_run_upgrade)
        assert (await conn.execute(text(TABLE))).scalar_one() == 0
        assert (await conn.execute(text(COLUMN))).scalar_one() == 0
        kept = (await conn.execute(text("SELECT domain FROM js_browser_domains"))).scalars().all()
        assert kept == ["careers.example.test"], "the domain's own record stays; only the chosen browser goes"
        await conn.run_sync(_run_upgrade)
        assert (await conn.execute(text(TABLE))).scalar_one() == 0
