"""Migration 0215: four indexes for reads that scanned a table (docs/spec/backlog/performance-plan.md, 2D).

Each statement that uses one must write the text the index writes (SQLite matches an expression index, or the
condition of a partial one, by text, and a statement that does not match scans without saying so), so each test runs the
statement the code really issues, captured with its arguments, and asks `EXPLAIN QUERY PLAN` which index it reads. The
expression statements are also compared, role for role, with the old spellings (`column["key"].as_string()`, the path
and the empty list sent as arguments). Synthetic roles only.
"""

import importlib.util
import re
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import event, func, or_, select, text

from app import db
from app.jobsearch import models
from app.jobsearch.browser import go_checks
from app.jobsearch.models import Opportunity, StageMove
from app.jobsearch.pipeline import page, placement
from app.jobsearch.research import analysis
from app.models.work import TrailEvent
from app.timeutil import owner_today
from tests.support import OWNER

_path = db.BACKEND_DIR / "migrations" / "versions" / "0215_read_indexes.py"
_spec = importlib.util.spec_from_file_location("migration_0215", _path)
m = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(m)

NAMES = [name for name, _table, _statement in m.INDEXES]
SQL_OF = "SELECT name, sql FROM sqlite_master WHERE type = 'index' AND name IN ({})"


def _same(sql: str) -> str:
    return re.sub(r"\s+", " ", sql.replace("(", " ( ").replace(")", " ) ")).strip().lower()


def _run_upgrade(conn) -> None:
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    with Operations.context(MigrationContext.configure(conn)):
        m.upgrade()


async def _index_sql(engine) -> dict[str, str]:
    async with engine.connect() as conn:
        rows = (await conn.execute(text(SQL_OF.format(", ".join(f"'{n}'" for n in NAMES))))).all()
    return {name: sql for name, sql in rows}


def _role(n: int, status: str = "first_impression", **fields) -> Opportunity:
    return Opportunity(owner=OWNER, slug=f"r{n}", company=f"Company {n}", title=f"Title {n}", match_key=f"key-{n}",
                       status=status, origin="scout", **fields)


async def _captured(engine, work) -> list[tuple[str, tuple]]:
    """The statements `work(session)` issues, with their arguments."""
    seen: list[tuple[str, tuple]] = []

    def noted(_conn, _cursor, statement, parameters, _context, _many) -> None:
        seen.append((statement, tuple(parameters)))

    event.listen(engine.sync_engine, "before_cursor_execute", noted)
    try:
        async with db.session_factory()() as session:
            await work(session)
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", noted)
    return seen


async def _plan(engine, statement: str, parameters: tuple) -> str:
    """The plan of the statement on a file that has its planner figures (`ANALYZE`), as the live file has."""
    async with engine.begin() as conn:
        await conn.exec_driver_sql("ANALYZE")
        rows = (await conn.exec_driver_sql("EXPLAIN QUERY PLAN " + statement, parameters)).all()
    return " | ".join(str(r[3]) for r in rows)


FILLER = 1500  # rows of other roles, so that a read through an index beats a scan of the table, as it does live


async def _fill_roles(n: int = FILLER) -> None:
    async with db.session_factory()() as session:
        session.add_all(_role(1000 + i, status="gated_out", analysis_state="none") for i in range(n))
        await session.commit()


# --- the migration ------------------------------------------------------------------------------------------------


async def test_the_migration_makes_each_index_as_the_models_do_and_a_second_run_changes_nothing(js):
    fresh = await _index_sql(js)
    assert sorted(fresh) == sorted(NAMES)
    async with js.begin() as conn:
        for name in NAMES:
            await conn.execute(text(f"DROP INDEX {name}"))
    assert await _index_sql(js) == {}
    async with js.begin() as conn:
        await conn.run_sync(_run_upgrade)
    made = await _index_sql(js)
    assert {k: _same(v) for k, v in made.items()} == {k: _same(v) for k, v in fresh.items()}
    async with js.begin() as conn:
        await conn.run_sync(_run_upgrade)
    assert await _index_sql(js) == made


def test_the_migration_follows_0214():
    assert (m.revision, m.down_revision) == ("0215", "0214")


# --- the statements read each index -------------------------------------------------------------------------------


async def test_the_gap_reads_the_applications_by_the_partial_index_and_spells_the_stages_out(js):
    async def work(session):
        await go_checks.gap_ends(session, OWNER, owner_today())

    async with db.session_factory()() as session:
        await go_checks.profile_store.current(session, OWNER)
    from app.jobsearch.missions import numbers as mission_numbers

    async with db.session_factory()() as session:
        await mission_numbers.save(session, OWNER, {"days_between_employer_applications": 60}, by="owner")
        await session.commit()
    reads = [(s, p) for s, p in await _captured(js, work) if "js_stage_moves" in s and "FROM js_opportunities" in s]
    assert len(reads) == 2, reads
    for statement, parameters in reads:
        assert "'applied'" in statement and "'active_discussion'" in statement, statement
        assert "ix_js_stage_moves_applications" in await _plan(js, statement, parameters)
    from app.jobsearch import stages

    assert (stages.APPLIED, stages.ACTIVE_DISCUSSION) == ("applied", "active_discussion")  # the index's text


async def test_a_roles_page_reads_its_history_by_the_role_index(js):
    async with db.session_factory()() as session:
        role = _role(1)
        session.add(role)
        await session.flush()
        session.add(TrailEvent(owner=OWNER, event="moved", actor="person", who="You", sentence="Moved.",
                               link_kind="opportunity", link_id=role.id))
        session.add_all(TrailEvent(owner=OWNER, event="moved", actor="agent", who="App", sentence="Other.",
                                   link_kind="opportunity", link_id=uuid.uuid4()) for _ in range(FILLER))
        await session.commit()

    async def work(session):
        found = await session.get(Opportunity, role.id)
        events = await page.timeline(session, OWNER, found, text_read=True)
        assert any(e["sentence"] == "Moved." for e in events)

    reads = [(s, p) for s, p in await _captured(js, work) if "FROM trail_events" in s]
    assert len(reads) == 1, reads
    assert "ix_trail_events_role_lines" in await _plan(js, *reads[0])


def _read_roles() -> list[Opportunity]:
    """Done roles with a Second Impression of every shape the three statements meet, and ones they must leave out."""
    done = {"analysis_state": "done"}
    shapes = [
        {"deck_read": True, "required": ["a"], "place": "Remote"},
        {"deck_read": True, "preferred": ["a"], "place": None},
        {"deck_read": True, "responsibilities": ["a"], "place": "Anytown, ST"},
        {"deck_read": True, "required": [], "preferred": [], "responsibilities": []},
        {"deck_read": True, "required": ["a"], "place": 7},
        {"deck_read": True, "required": ["a"], "place": {"city": "x"}},
        {"deck_read": True},
        {"deck_read": "1", "required": ["a"], "place": "text one"},
        {"deck_read": False, "required": ["a"], "place": "Not a second impression"},
        {"required": ["a"], "place": "No stamp"},
    ]
    roles = [_role(i, analysis=a, **done) for i, a in enumerate(shapes)]
    roles.append(_role(20, analysis={"deck_read": True, "required": ["a"], "place": "Waiting"},
                       analysis_state="waiting"))
    roles.append(_role(21, analysis=None, **done))
    return roles


def _wanted(roles: list[Opportunity]) -> list[uuid.UUID]:
    return [r.id for r in roles] + [uuid.uuid4() for _ in range(placement.OWNER_WIDE_AT)]  # more than the ids' bound


async def test_the_owner_wide_reads_of_graded_and_place_use_the_covering_index_and_answer_as_before(js):
    roles = _read_roles()
    async with db.session_factory()() as session:
        session.add_all(roles)
        # Done roles with no Second Impression, as the live file holds most of them: with only the dozen above, the
        # done index and the read index cost the planner the same and it took either, by chance, about one run in
        # two (found in 3.1.5's whole check). These the statements leave out, so the answers below are unchanged.
        session.add_all(_role(5000 + i, analysis_state="done", analysis={"required": ["a"]}) for i in range(200))
        await session.commit()
    await _fill_roles()
    ids = _wanted(roles)

    async def work(session):
        await placement._read(session, OWNER, ids)
        await placement._place_said(session, OWNER, ids)

    reads = [(s, p) for s, p in await _captured(js, work) if "deck_read" in s]
    assert len(reads) == 2, reads
    for statement, parameters in reads:
        assert "CAST(json_extract(js_opportunities.analysis, '$.deck_read') AS BOOLEAN) IS 1" in statement
        assert "ix_js_opportunities_owner_read" in await _plan(js, statement, parameters), statement
    # the old spellings: the path as an argument, the empty list as an argument, the boolean read of a quoted path
    old_flag = Opportunity.analysis[analysis.DECK_READ].as_boolean()
    old_graded = or_(*(func.coalesce(Opportunity.analysis[part].as_string(), "[]") != "[]" for part in analysis.GRADED))
    old_place = Opportunity.analysis["place"].as_string()
    async with db.session_factory()() as session:
        base = (Opportunity.owner == OWNER, Opportunity.analysis_state == analysis.DONE)
        old_g = dict((await session.execute(select(Opportunity.id, old_graded).where(*base, old_flag.is_(True)))).all())
        new_g = dict((await session.execute(select(Opportunity.id, analysis.graded_something()).where(
            *base, analysis.deck_read_flag().is_(True)))).all())
        old_p = dict((await session.execute(select(Opportunity.id, old_place).where(*base, old_flag.is_(True)))).all())
        new_p = await placement._place_said(session, OWNER, ids)
        old_r = set(await session.scalars(select(Opportunity.id).where(*base, old_flag.is_(True))))
        new_r = set(await session.scalars(select(Opportunity.id).where(*base, analysis.deck_read_flag().is_(True))))
    assert old_r == new_r and len(old_r) == 8, (old_r, new_r)
    assert {k: bool(v) for k, v in old_g.items()} == {k: bool(v) for k, v in new_g.items()}
    assert old_p == {k: v for k, v in new_p.items() if k in old_p} and set(old_p) == set(new_p)
    assert len([v for v in new_g.values() if v]) == 6 and "Remote" in new_p.values()


async def test_the_roles_the_app_gave_up_on_are_read_by_the_partial_index_and_are_the_same_roles(js):
    given_up = [_role(1, analysis={models.POSTING_NOT_FOUND: True}, analysis_state="no_text"),
                _role(2, analysis={"ask": {}}, analysis_state="no_text"),
                _role(3, analysis={models.POSTING_NOT_FOUND: None}, analysis_state="no_text"),
                _role(4, analysis=None, analysis_state="no_text"),
                _role(5, analysis={models.POSTING_NOT_FOUND: True}, analysis_state="done")]
    async with db.session_factory()() as session:
        session.add_all(given_up)
        await session.commit()
    await _fill_roles()
    query = select(Opportunity.id).where(Opportunity.owner == OWNER, Opportunity.analysis_state == analysis.NO_TEXT,
                                         ~models.posting_still_sought())
    old = select(Opportunity.id).where(Opportunity.owner == OWNER, Opportunity.analysis_state == analysis.NO_TEXT,
                                       Opportunity.analysis["posting_not_found"].as_string().is_not(None))

    async def work(session):
        await session.execute(query)

    [(statement, parameters)] = [r for r in await _captured(js, work) if "posting_not_found" in r[0]]
    assert "ix_js_opportunities_owner_not_found" in await _plan(js, statement, parameters)
    async with db.session_factory()() as session:
        new_ids = set(await session.scalars(query))
        old_ids = set(await session.scalars(old))
    assert new_ids == old_ids == {given_up[0].id}


async def test_the_stage_moves_of_an_application_are_the_only_ones_in_the_partial_index(js):
    async with db.session_factory()() as session:
        role = _role(1)
        session.add(role)
        await session.flush()
        for stage in ("landing_zone", "applied", "active_discussion", "gone_quiet"):
            session.add(StageMove(owner=OWNER, role_id=role.id, to_status=stage,
                                  at=datetime.now(UTC) - timedelta(days=1)))
        await session.commit()
    async with js.connect() as conn:
        counted = (await conn.execute(text(
            "SELECT count(*) FROM js_stage_moves INDEXED BY ix_js_stage_moves_applications "
            "WHERE to_status IN ('applied', 'active_discussion')"))).scalar_one()
    assert counted == 2


# --- migration 0218: the day's count of analyses begun --------------------------------------------------------------

_path_0218 = db.BACKEND_DIR / "migrations" / "versions" / "0218_analyses_begun_index.py"
_spec_0218 = importlib.util.spec_from_file_location("migration_0218", _path_0218)
m218 = importlib.util.module_from_spec(_spec_0218)
_spec_0218.loader.exec_module(m218)


def test_the_asked_index_migration_follows_0217():
    assert (m218.revision, m218.down_revision) == ("0218", "0217")


async def test_the_asked_index_is_made_as_the_models_do_and_a_second_run_changes_nothing(js):
    async def one() -> str | None:
        async with js.connect() as conn:
            return (await conn.execute(text(
                "SELECT sql FROM sqlite_master WHERE type = 'index' AND name = :n"), {"n": m218.NAME})).scalar()

    fresh = await one()
    assert fresh is not None
    async with js.begin() as conn:
        await conn.execute(text(f"DROP INDEX {m218.NAME}"))
    assert await one() is None
    async with js.begin() as conn:
        await conn.run_sync(lambda c: _upgrade_with(m218, c))
    assert _same(await one() or "") == _same(fresh)
    async with js.begin() as conn:
        await conn.run_sync(lambda c: _upgrade_with(m218, c))
    assert _same(await one() or "") == _same(fresh)


def _upgrade_with(module, conn) -> None:
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    with Operations.context(MigrationContext.configure(conn)):
        module.upgrade()


async def test_the_days_count_of_analyses_begun_is_read_by_the_asked_index(js):
    from app.jobsearch.pipeline import deck

    async with db.session_factory()() as session:
        session.add_all(_role(i, analysis_asked_at=datetime.now(UTC) - timedelta(hours=i)) for i in range(4))
        await session.commit()
    await _fill_roles()

    async def work(session):
        await deck.analyses_begun_today(session, OWNER, owner_today())
        await deck.analyses_begun_today(session, OWNER, owner_today(), app_only=True)

    reads = [(s, p) for s, p in await _captured(js, work) if "count(js_opportunities.id)" in s]
    assert len(reads) == 2, reads
    for statement, parameters in reads:
        assert "ix_js_opportunities_owner_asked" in await _plan(js, statement, parameters)
