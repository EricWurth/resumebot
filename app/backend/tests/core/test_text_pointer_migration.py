"""Migration 0195 adds `js_opportunities.text_posting_id` and `js_postings.text_let_go_at`, nullable, nothing written
(docs/PRD.md 58). It applies on a database at 0194 and leaves a file made from the models the same as one migrated."""

import importlib.util

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

from app import db

_path = db.BACKEND_DIR / "migrations" / "versions" / "0195_text_posting_pointer.py"
_spec = importlib.util.spec_from_file_location("migration_0195", _path)
m = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(m)


def _database_at_0194() -> sa.Engine:
    engine = sa.create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(sa.text("CREATE TABLE js_opportunities (id CHAR(32) PRIMARY KEY, description TEXT)"))
        conn.execute(sa.text("CREATE TABLE js_postings (id CHAR(32) PRIMARY KEY, current_cleansed_id CHAR(32))"))
        conn.execute(sa.text("INSERT INTO js_opportunities VALUES ('a', 'kept')"))
        conn.execute(sa.text("INSERT INTO js_postings VALUES ('p', NULL)"))
    return engine


def _upgrade(conn) -> None:
    with Operations.context(MigrationContext.configure(conn)):
        m.upgrade()


def test_the_migration_follows_0194():
    assert (m.revision, m.down_revision) == ("0195", "0194")


def test_it_adds_the_two_columns_empty_and_changes_no_row():
    engine = _database_at_0194()
    with engine.begin() as conn:
        _upgrade(conn)
        inspector = sa.inspect(conn)
        opp = {c["name"]: c for c in inspector.get_columns("js_opportunities")}
        post = {c["name"]: c for c in inspector.get_columns("js_postings")}
        assert opp["text_posting_id"]["nullable"] and post["text_let_go_at"]["nullable"]
        row = conn.execute(sa.text("SELECT description, text_posting_id FROM js_opportunities")).one()
        assert tuple(row) == ("kept", None)
        assert conn.execute(sa.text("SELECT text_let_go_at FROM js_postings")).scalar_one() is None
        assert not inspector.get_foreign_keys("js_opportunities")


def test_a_second_run_changes_nothing():
    engine = _database_at_0194()
    with engine.begin() as conn:
        _upgrade(conn)
        _upgrade(conn)
        assert [c["name"] for c in sa.inspect(conn).get_columns("js_postings")].count("text_let_go_at") == 1


async def test_a_file_made_from_the_models_has_the_columns_the_migration_adds_and_alike(js):
    async with db.session_factory()() as session:
        opp = (await session.execute(sa.text("PRAGMA table_info(js_opportunities)"))).all()
        post = (await session.execute(sa.text("PRAGMA table_info(js_postings)"))).all()
    made = {(r[1], r[3]) for r in opp if r[1] == "text_posting_id"} | {(r[1], r[3]) for r in post
                                                                       if r[1] == "text_let_go_at"}
    assert made == {("text_posting_id", 0), ("text_let_go_at", 0)}, "both there, both nullable"
    migrated = _database_at_0194()
    with migrated.begin() as conn:
        _upgrade(conn)
        types = {c["name"]: str(c["type"]) for t in ("js_opportunities", "js_postings")
                 for c in sa.inspect(conn).get_columns(t)}
    made_types = {r[1]: r[2] for r in opp + post if r[1] in {"text_posting_id", "text_let_go_at"}}
    assert {k: v.split("(")[0] for k, v in made_types.items()} == {
        k: types[k].split("(")[0] for k in made_types}, "the same column types"
