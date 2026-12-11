"""Migration 0184: the partial index (owner, employer_id) on the postings of roles, for the Employers read. Made up."""

import importlib.util
import uuid
from types import SimpleNamespace

from sqlalchemy import func, select, text

from app import db
from app.jobsearch.models import Employer
from app.sites import where_view

_path = db.BACKEND_DIR / "migrations" / "versions" / "0184_postings_owner_employer_role_index.py"
_spec = importlib.util.spec_from_file_location("migration_0184", _path)
m = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(m)

SQL = "SELECT sql FROM sqlite_master WHERE type = 'index' AND name = :name"


async def test_the_employers_read_of_postings_with_a_role_searches_the_new_index(lite):
    """Was: the read of an employer's postings that became a role (`where_view._postings_of`) had no index on the
    employer and read the owner's postings. Now its plan searches the owner-and-employer index."""
    sites = [SimpleNamespace(id=uuid.uuid4(), employer_id=uuid.uuid4())]
    statement = where_view._postings_of("o", sites, [])
    compiled = statement.compile(dialect=db.engine().dialect, compile_kwargs={"literal_binds": True})
    async with lite.connect() as conn:
        plan = "\n".join(r[3] for r in (await conn.execute(text("EXPLAIN QUERY PLAN " + str(compiled)))).all())
    assert "ix_js_postings_owner_employer_role (owner=? AND employer_id=?)" in plan, plan


async def test_the_migration_makes_the_same_index_as_the_models_and_a_second_run_changes_nothing(lite):
    async with lite.begin() as conn:
        made = (await conn.execute(text(SQL), {"name": m.NAME})).scalar_one()
        await conn.execute(text(f"DROP INDEX {m.NAME}"))
        await conn.run_sync(lambda c: m.add_index(c))
        assert (await conn.execute(text(SQL), {"name": m.NAME})).scalar_one() == made
        await conn.run_sync(lambda c: m.add_index(c))
        assert (await conn.execute(text(SQL), {"name": m.NAME})).scalar_one() == made
    assert "WHERE opportunity_id IS NOT NULL" in made


_path_0187 = db.BACKEND_DIR / "migrations" / "versions" / "0187_opportunities_owner_employer_status_index.py"


def _load_0187():
    spec = importlib.util.spec_from_file_location("migration_0187", _path_0187)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


async def test_the_open_count_of_the_employers_list_searches_the_status_index(lite):
    """Was: the open count (`core._view_clause`, view open) used the (owner, employer_id, company) index, which lacks
    the status, and read each role's row (95 to 180 ms warm, 1.6 s cold). Now it searches the index that holds the
    status, and the plan is COVERING because the EXISTS selects a constant, so no role row is read."""
    from app.jobsearch.employers import core

    statement = select(func.count()).select_from(Employer).where(Employer.owner == "o", core._view_clause("open", "o"))
    compiled = statement.compile(dialect=db.engine().dialect, compile_kwargs={"literal_binds": True})
    async with lite.connect() as conn:
        plan = "\n".join(r[3] for r in (await conn.execute(text("EXPLAIN QUERY PLAN " + str(compiled)))).all())
    want = "USING COVERING INDEX ix_js_opportunities_owner_employer_status (owner=? AND employer_id=? AND status=?)"
    assert want in plan, plan


async def test_migration_0187_makes_the_same_index_as_the_models_and_a_second_run_changes_nothing(lite):
    m7 = _load_0187()
    assert m7.down_revision == "0186"
    async with lite.begin() as conn:
        made = (await conn.execute(text(SQL), {"name": m7.NAME})).scalar_one()
        await conn.execute(text(f"DROP INDEX {m7.NAME}"))
        await conn.run_sync(lambda c: m7.add_index(c))
        assert (await conn.execute(text(SQL), {"name": m7.NAME})).scalar_one() == made
        await conn.run_sync(lambda c: m7.add_index(c))
        assert (await conn.execute(text(SQL), {"name": m7.NAME})).scalar_one() == made
