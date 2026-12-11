"""A merge holds the database's one write turn for as short a time as it can (the owner, 2026-12-05: one employer merge
held it 100 seconds). Each pin is a plan or a statement, never a clock: the statements a merge sends name an index
and no table is read through for the rows of one posting, one employer or one role. Everything here is made up."""

import importlib.util

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import event

from app import db
from app.jobsearch.employers import records as employer_records
from app.jobsearch.models import JobPosting
from tests.employer_builders import make_employer, make_posting, make_role
from tests.jobsearch.example_world import example_world  # noqa: F401  (the fixture)
from tests.support import OWNER

pytestmark = pytest.mark.usefixtures("example_world")

_path = db.BACKEND_DIR / "migrations" / "versions" / "0208_posting_foreign_key_indexes.py"
_spec = importlib.util.spec_from_file_location("migration_0208", _path)
m = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(m)

INDEXES = {"ix_js_raw_postings_posting_id": "js_raw_postings", "ix_js_browser_items_posting_id": "js_browser_items",
           "ix_js_opportunities_text_posting": "js_opportunities", "ix_trail_events_employer_lines": "trail_events"}


def _plan(conn, statement: str, *params) -> str:
    return " | ".join(row[3] for row in conn.exec_driver_sql(f"EXPLAIN QUERY PLAN {statement}", params))


def test_the_revision_follows_the_head():
    assert (m.revision, m.down_revision) == ("0208", "0207")


def test_the_migration_makes_each_index_once_and_runs_twice_without_harm():
    engine = sa.create_engine("sqlite://")
    meta = sa.MetaData()
    for table in ("js_raw_postings", "js_browser_items"):
        sa.Table(table, meta, sa.Column("id", sa.Integer, primary_key=True), sa.Column("posting_id", sa.String))
    sa.Table("js_opportunities", meta, sa.Column("id", sa.Integer, primary_key=True), sa.Column("owner", sa.String),
             sa.Column("text_posting_id", sa.String))
    sa.Table("trail_events", meta, sa.Column("id", sa.Integer, primary_key=True), sa.Column("owner", sa.String),
             sa.Column("link_id", sa.String), sa.Column("link_kind", sa.String))
    meta.create_all(engine)
    with engine.begin() as conn:
        for _ in range(2):
            with Operations.context(MigrationContext.configure(conn)):
                m.upgrade()
        have = {i["name"] for table in set(INDEXES.values()) for i in sa.inspect(conn).get_indexes(table)}
    assert set(INDEXES) <= have


async def test_the_schema_has_the_indexes_and_the_lookups_of_a_deleted_posting_use_them(js):
    async with js.begin() as conn:
        have = await conn.run_sync(lambda c: {
            i["name"] for table in set(INDEXES.values()) for i in sa.inspect(c).get_indexes(table)})
        raw = await conn.run_sync(lambda c: _plan(c, "SELECT 1 FROM js_raw_postings WHERE posting_id = ?", "x"))
        items = await conn.run_sync(lambda c: _plan(c, "SELECT 1 FROM js_browser_items WHERE posting_id = ?", "x"))
        roles = await conn.run_sync(lambda c: _plan(
            c, "SELECT id FROM js_opportunities WHERE owner = ? AND text_posting_id = ?", "o", "x"))
    assert set(INDEXES) <= have
    assert "ix_js_raw_postings_posting_id" in raw and "SCAN" not in raw
    assert "ix_js_browser_items_posting_id" in items and "SCAN" not in items
    assert "ix_js_opportunities_text_posting" in roles


async def test_a_merge_reads_no_table_through_for_a_posting_a_role_or_the_lines_about_an_employer(js):
    async with db.session_factory()() as session:
        keep = await make_employer(session, "Harbor Mutual")
        away = await make_employer(session, "Harbor Mutual Insurance")
        session.add_all([make_role(away, "Director C"), make_posting(keep, "p1"), make_posting(away, "p1"),
                         make_posting(away, "p2")])
        await session.commit()
        keep_id, away_id = keep.id, away.id
    sent: list[tuple[str, tuple]] = []

    @event.listens_for(js.sync_engine, "before_cursor_execute")
    def _watch(conn, cursor, statement, parameters, context, executemany):
        sent.append((statement, tuple(parameters) if isinstance(parameters, (list, tuple)) else ()))

    try:
        async with db.session_factory()() as session:
            done = await employer_records.merge(session, OWNER, keep_id, away_id, why="a test", defer_refresh=True)
            await session.commit()
    finally:
        event.remove(js.sync_engine, "before_cursor_execute", _watch)
    assert done.folded == 1 and done.postings == 1
    wanted = {"UPDATE trail_events": "ix_trail_events_employer_lines",
              "FROM js_opportunities WHERE js_opportunities.owner = ? AND js_opportunities.text_posting_id":
              "ix_js_opportunities_text_posting"}
    async with js.connect() as conn:
        for start, index in wanted.items():
            statements = [(s, p) for s, p in sent if start in " ".join(s.split())]
            assert statements, f"the merge sent no statement like {start!r}"
            for statement, params in statements:
                marks = statement.replace("RETURNING id", "")
                plan = await conn.run_sync(lambda c, sql=marks, ps=params: _plan(c, " ".join(sql.split()), *ps))
                assert index in plan and "SCAN" not in plan, (statement, plan)


async def test_a_posting_folded_into_its_twin_is_gone_and_the_twin_keeps_the_role(js):
    async with db.session_factory()() as session:
        keep = await make_employer(session, "Harbor Mutual")
        away = await make_employer(session, "Harbor Mutual Insurance")
        session.add_all([make_posting(keep, "p1"), make_posting(away, "p1")])
        await session.commit()
        keep_id, away_id = keep.id, away.id
    async with db.session_factory()() as session:
        await employer_records.merge(session, OWNER, keep_id, away_id, why="a test", defer_refresh=True)
        await session.commit()
        left = (await session.scalars(sa.select(JobPosting).where(JobPosting.owner == OWNER))).all()
    assert [(p.employer_id, p.ext_id) for p in left] == [(keep_id, "p1")]
