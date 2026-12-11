"""Migration 0204 (the outcome stamps, the owner, 2026-12-02): adds `js_packets.writer` and
`js_opportunities.applied_packet_id` where they are missing, fills the link for roles applied before, and changes
nothing on a schema that has them."""

import importlib.util

from sqlalchemy import text

from app import db

_path = db.BACKEND_DIR / "migrations" / "versions" / "0204_outcome_stamps.py"
_spec = importlib.util.spec_from_file_location("migration_0204", _path)
m = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(m)

WRITER = "SELECT count(*) FROM pragma_table_info('js_packets') WHERE name = 'writer'"
LINK = "SELECT count(*) FROM pragma_table_info('js_opportunities') WHERE name = 'applied_packet_id'"


def _run_upgrade(conn):
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    with Operations.context(MigrationContext.configure(conn)):
        m.upgrade()


def _strip(conn):
    """The two columns taken away: the schema as 0203 left it."""
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    with Operations.context(MigrationContext.configure(conn)) as op:
        op.drop_index(m.INDEX, table_name="js_opportunities")
        with op.batch_alter_table("js_opportunities") as batch:
            batch.drop_constraint(m.LINK, type_="foreignkey")
            batch.drop_column("applied_packet_id")
        op.drop_column("js_packets", "writer")


async def _seed(conn):
    await conn.execute(text(
        "INSERT INTO js_opportunities (id, owner, slug, company, title, fit, origin, match_key, status, created_at, "
        "created_day) VALUES "
        "('r1', 'o', 'a', 'Co A', 'T', 5, 'scout', 'a|t', 'applied', '2026-11-01', '2026-11-01'), "
        "('r2', 'o', 'b', 'Co B', 'T', 5, 'scout', 'b|t', 'applied', '2026-11-01', '2026-11-01'), "
        "('r3', 'o', 'c', 'Co C', 'T', 5, 'scout', 'c|t', 'second_impression', '2026-11-01', '2026-11-01')"))
    await conn.execute(text(
        "INSERT INTO js_stage_moves (id, owner, role_id, from_status, to_status, at) VALUES "
        "('m1', 'o', 'r1', 'second_impression', 'applied', '2026-11-10 12:00:00'), "
        "('m1b', 'o', 'r1', 'applied', 'second_impression', '2026-11-12 12:00:00'), "
        "('m1c', 'o', 'r1', 'second_impression', 'applied', '2026-11-20 12:00:00'), "
        "('m2', 'o', 'r2', 'second_impression', 'applied', '2026-11-10 12:00:00')"))
    # r1: v1 replaced (before), v2 ready (before), v3 ready (after the first Applied: not the one sent), v4 held.
    # r2: only a packet made after the application. r3: never applied.
    await conn.execute(text(
        "INSERT INTO js_packets (id, owner, role_id, version, status, created_at, brief, resume, letter, comp, "
        "reasoning, checks) VALUES "
        "('p1', 'o', 'r1', 1, 'replaced', '2026-11-01 12:00:00', '{}', '{}', '{}', '{}', '{}', '[]'), "
        "('p2', 'o', 'r1', 2, 'ready', '2026-11-05 12:00:00', '{}', '{}', '{}', '{}', '{}', '[]'), "
        "('p3', 'o', 'r1', 3, 'ready', '2026-11-15 12:00:00', '{}', '{}', '{}', '{}', '{}', '[]'), "
        "('p4', 'o', 'r1', 4, 'held', '2026-11-06 12:00:00', '{}', '{}', '{}', '{}', '{}', '[]'), "
        "('p5', 'o', 'r2', 1, 'ready', '2026-11-11 12:00:00', '{}', '{}', '{}', '{}', '{}', '[]'), "
        "('p6', 'o', 'r3', 1, 'ready', '2026-11-01 12:00:00', '{}', '{}', '{}', '{}', '{}', '[]')"))


async def _links(conn):
    return dict((await conn.execute(text("SELECT id, applied_packet_id FROM js_opportunities"))).all())


async def test_a_fresh_schema_has_both_columns(lite):
    async with lite.connect() as conn:
        assert (await conn.execute(text(WRITER))).scalar_one() == 1
        assert (await conn.execute(text(LINK))).scalar_one() == 1


async def test_the_migration_runs_on_a_fresh_schema_and_changes_nothing(lite):
    async with lite.begin() as conn:
        await conn.run_sync(_run_upgrade)
        assert (await conn.execute(text(WRITER))).scalar_one() == 1
        assert (await conn.execute(text(LINK))).scalar_one() == 1


async def _old_schema(lite) -> None:
    """The database as 0203 left it, with roles, stage moves and packets in it. Foreign keys are off while the two
    columns are taken away (taking one off recreates the table), and on again after."""
    async with lite.connect() as conn:
        raw = await conn.get_raw_connection()
        await raw.driver_connection.execute("PRAGMA foreign_keys=OFF")
        await _seed(conn)
        await conn.run_sync(_strip)
        await conn.commit()
        await raw.driver_connection.execute("PRAGMA foreign_keys=ON")


async def test_it_adds_the_columns_fills_the_link_and_a_second_run_changes_nothing(lite):
    await _old_schema(lite)
    async with lite.begin() as conn:  # foreign keys on, as in the app: the roles' packets and moves must survive
        assert (await conn.execute(text(WRITER))).scalar_one() == 0
        assert (await conn.execute(text(LINK))).scalar_one() == 0
        await conn.run_sync(_run_upgrade)
        assert (await conn.execute(text(WRITER))).scalar_one() == 1
        assert (await conn.execute(text(LINK))).scalar_one() == 1
        first = await _links(conn)
        assert first == {"r1": "p2", "r2": None, "r3": None}
        assert (await conn.execute(text("SELECT count(*) FROM js_packets"))).scalar_one() == 6
        assert (await conn.execute(text("SELECT count(*) FROM js_stage_moves"))).scalar_one() == 4
        assert (await conn.execute(text("SELECT DISTINCT writer FROM js_packets"))).scalars().all() == ["{}"]
        await conn.run_sync(_run_upgrade)
        assert await _links(conn) == first


async def test_the_added_link_empties_when_its_packet_goes(lite):
    await _old_schema(lite)
    async with lite.begin() as conn:
        await conn.run_sync(_run_upgrade)
        await conn.execute(text("DELETE FROM js_packets WHERE id = 'p2'"))
        assert (await _links(conn))["r1"] is None
