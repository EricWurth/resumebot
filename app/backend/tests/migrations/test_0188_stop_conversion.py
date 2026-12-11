"""Migration 0188: a stop stored on a host shared by employers moves to the employer board that refused, and a second
run changes nothing. Hosts are made up under `example.test`; no network."""

import importlib.util

import pytest
from sqlalchemy import text

from app import db
from app.sites import registry
from app.sites.registry import Registry
from app.sites.schema import Runbook

_path = db.BACKEND_DIR / "migrations" / "versions" / "0188_convert_host_stops_to_board_stops.py"
_spec = importlib.util.spec_from_file_location("migration_0188", _path)
m = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(m)

SHARED = "segsys.example.test"
SOLO = "solosys.example.test"
A, B = f"https://{SHARED}/board-a/jobs/1", f"https://{SHARED}/board-b/jobs/2"
A_KEY = f"{SHARED}|board-a"
DOCS = [
    {"schema": 1, "key": "segsys", "name": "Segsys", "kind": "job_system", "hosts": [SHARED], "order": 72,
     "stop_scope": "first_path_segment", "address": {}},
    {"schema": 1, "key": "solosys", "name": "Solosys", "kind": "job_system", "hosts": [SOLO], "order": 73,
     "address": {}},
]
AT = "2026-11-20 03:00:00"


@pytest.fixture(autouse=True)
def made_up_registry():
    real = registry.current()
    reg = Registry([*real.runbooks, *(Runbook.model_validate(d) for d in DOCS)], real.problems,
                   restricted_present=real.restricted_present, terms=real._terms,  # pyright: ignore[reportPrivateUsage]
                   hook_folder=real._hook_folder)  # pyright: ignore[reportPrivateUsage]
    with registry.replaced(reg):
        yield


async def _domain(conn, key: str, *, why="refused", until=None, refusals=2, browser=None) -> None:
    # The database this migration meets still holds the column of the owner's chosen browser (dropped by 0192).
    has = await conn.execute(text("SELECT 1 FROM pragma_table_info('js_browser_domains') WHERE name = 'browser'"))
    if not has.first():
        await conn.execute(text("ALTER TABLE js_browser_domains ADD COLUMN browser VARCHAR(10)"))
    await conn.execute(text(
        "INSERT INTO js_browser_domains (id, owner, domain, stopped_at, stopped_for, stopped_until, refusals, browser) "
        "VALUES (:id, 'o', :d, :at, :why, :until, :n, :browser)"),
        {"id": f"{abs(hash(key)):032x}", "d": key, "at": AT, "why": why, "until": until, "n": refusals,
         "browser": browser})


async def _item(conn, n: int, link: str, note: str, done: str) -> None:
    await conn.execute(text(
        "INSERT INTO js_browser_items (id, owner, kind, target, link, domain, state, tries, last_result, last_note, "
        "next_at, priority, code_only, done_at, created_at) VALUES (:id, 'o', 'read', :t, :link, :d, 'stuck', 0, "
        "'blocked', :note, :done, 1, 0, :done, :done)"),
        {"id": f"{n:032x}", "t": f"t{n}", "link": link, "d": "example.test", "note": note, "done": done})


async def _rows(conn) -> dict[str, tuple]:
    return {r[0]: tuple(r[1:]) for r in (await conn.execute(text(
        "SELECT domain, stopped_at IS NOT NULL, stopped_for, stopped_until, refusals FROM js_browser_domains"))).all()}


def _run(conn):
    return m.convert(conn)


async def test_a_stop_for_good_on_a_shared_host_becomes_that_boards_stop_and_a_second_run_changes_nothing(lite):
    async with lite.begin() as conn:
        await _domain(conn, SHARED, why="403 at the board")
        await _item(conn, 1, B, f"{SHARED} is stopped: 403 at the board", "2026-11-20 03:05:00")  # held, newer
        await _item(conn, 2, A, "blocked: a bot check", "2026-11-20 03:00:00")  # the one that refused
        assert await conn.run_sync(_run) == (1, 0)
        once = await _rows(conn)
        assert set(once) == {A_KEY}, "the host's own row is gone"
        assert once[A_KEY] == (True, "403 at the board", None, 2), "for good, as it was"
        assert await conn.run_sync(_run) == (0, 0)
        assert await _rows(conn) == once


async def test_the_first_refusals_pause_keeps_its_end_and_count(lite):
    async with lite.begin() as conn:
        await _domain(conn, SHARED, until="2026-11-23 06:00:00", refusals=1)
        await _item(conn, 1, A, "blocked", "2026-11-20 03:00:00")
        await conn.run_sync(_run)
        assert (await _rows(conn))[A_KEY] == (True, "refused", "2026-11-23 06:00:00", 1)


async def test_the_address_in_the_stops_own_reason_is_used_when_no_item_names_one(lite):
    async with lite.begin() as conn:
        await _domain(conn, SHARED, why=f"answered 403 at {B}")
        await conn.run_sync(_run)
        assert set(await _rows(conn)) == {f"{SHARED}|board-b"}


async def test_a_shared_host_with_no_recoverable_address_is_lifted(lite):
    async with lite.begin() as conn:
        await _domain(conn, SHARED)
        assert await conn.run_sync(_run) == (0, 1)
        assert await _rows(conn) == {}


async def test_a_host_that_holds_a_browser_choice_keeps_its_row_without_the_stop(lite):
    async with lite.begin() as conn:
        await _domain(conn, SHARED, browser="camoufox")
        await conn.run_sync(_run)
        assert (await _rows(conn))[SHARED] == (False, None, None, 0)


async def test_a_single_employer_host_and_a_row_already_keyed_by_a_board_are_untouched(lite):
    async with lite.begin() as conn:
        await _domain(conn, SOLO)
        await _domain(conn, A_KEY)
        await _domain(conn, "system:segsys", until="2026-11-23 06:00:00", refusals=0)
        before = await _rows(conn)
        assert await conn.run_sync(_run) == (0, 0)
        assert await _rows(conn) == before
