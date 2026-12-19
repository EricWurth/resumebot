"""The app's database: its own engine and sessions, one metadata, and Alembic for the schema.

The app's tables sit on `app.database.Base` (the job-search tables, the agent, hand-out, task, notification and trail
tables). The process engine package keeps its tables on its own `process_engine.base.Base`; of those this app owns the
four live-run tables (instances, tokens, waits, history), the files runs started on and the owner's versions of the
process files. The engine's shadow, mode and gate tables are not this app's: the migrations never create them.

The database is SQLite in WAL mode: every connection is opened with
the PRAGMAs below and works under the writer turn (`_guard`): one writer at a time for a file, queued in the app, and a
statement that runs past its limit is interrupted. A call that only reads takes a reader's session (`ReadSession`,
`read_session_factory`): it takes no turn and never waits for a writer, and a write in it raises (`WriteInReader`).
The schema is Alembic's (`backend/migrations/`): `init_schema` runs `upgrade head` and is safe on every start. An empty
file is not migrated from the first migration (those are Postgres-era and never run here): it is made from the models
by `create_schema` and stamped at head, and only migrations written after that run on it.
"""

import asyncio
import contextlib
import contextvars
import functools
import gc
import json
import logging
import os
import re
import sqlite3
import sys
import time
import traceback
import weakref
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine, Iterable, Iterator
from contextvars import ContextVar
from pathlib import Path
from typing import Annotated, Any

from alembic import command
from alembic.config import Config
from fastapi import Depends
from sqlalchemy import String, Uuid, bindparam, event, func, inspect, select, text
from sqlalchemy.dialects import sqlite
from sqlalchemy.engine import Connection
from sqlalchemy.exc import TimeoutError as PoolTimeout
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session as SyncSession
from sqlalchemy.types import TypeEngine
from sqlalchemy.util import await_only

from app import night_log, program
from app.config import settings as base_settings
from app.errors import Busy
from app.settings import settings

log = logging.getLogger(__name__)

_engine: AsyncEngine | None = None
_sessions: async_sessionmaker[AsyncSession] | None = None
_read_sessions: async_sessionmaker[AsyncSession] | None = None

#: The tables this app owns and Alembic manages. (The process engine's shadow, mode and gate tables share the metadata
#: but are not made here.)
OWNED_TABLES = frozenset({
    "js_opportunities", "js_search_runs", "profile_versions", "js_packets", "js_employers",
    "js_missions", "js_mission_runs", "js_mission_changes", "js_stage_moves",
    "js_postings", "js_parse_jobs", "js_role_tag_jobs", "js_sites", "js_site_skills", "projects", "plans", "plan_items",
    "plan_tasks", "review_reports", "lessons", "js_check_jobs", "js_fits_none_ok", "js_instruction_files",
    "js_gap_runs", "js_gap_drafts", "js_gap_answers", "agent_runners", "agent_kind_pauses",
    "proc_instances", "proc_tokens", "proc_waits", "proc_history", "proc_files", "proc_versions",
    "agent_roles", "agent_connections", "task_handouts", "tasks", "notifications", "trail_events",
    "js_browser_items", "js_browser_attempts", "js_browser_domains", "js_cost_nights", "js_agent_spend", "js_go_runs",
    "js_story_library", "js_seat_runs", "js_structured_records", "js_raw_postings", "js_cleansed_postings",
    "js_role_ranks", "js_site_recordings", "js_site_recipes", "js_hand_outs",
    "js_interviews", "js_interview_preps", "js_employer_list",
    "js_action_runs", "js_mail_messages", "js_mail_logins",
    "js_gap_cards", "js_gap_not_true", "js_gap_coach_jobs", "js_proposals", "js_todos", "js_queue_dirty",
    "js_engine_facts", "js_bot_checks", "js_read_groups", "js_cloudflare_hosts",
    "js_robots_copies", "js_claude_api_requests", "js_packet_folders",
    "js_board_reads", "js_role_opens",
})

#: backend/ (the folder with alembic.ini and migrations/), from backend/app/db.py.
BACKEND_DIR = Path(__file__).resolve().parents[1]


def database_url() -> str:
    """The database this install uses: JOBSEARCH_DATABASE_URL (tests: DATABASE_URL). Neither set is a setup mistake, so
    the start stops with that said, rather than reaching for a database on localhost."""
    url = settings.database_url or base_settings.database_url
    if not url:
        raise RuntimeError("no database URL: set JOBSEARCH_DATABASE_URL")
    return url


# --- the limits every connection works under --------------------------------------------------------------------
#
# The app can freeze in one way: one long transaction holds what every other call
# needs (the browser mission's row, the scout's connection), the others queue behind it, each holding a pooled
# connection, until the pool is gone and even /health cannot answer. SQLite has one writer, so the same
# shape would end the same way; these limits make it end by itself:
#
# - the writer's turn is waited for a few seconds at most (`LOCK_TIMEOUT_MS`): the waiter is told the app is busy
#   (`Busy`) and lets its connection go, instead of joining a queue that holds the pool;
# - a statement of a request or a tool call runs for a bounded time (`STATEMENT_TIMEOUT_MS`), enforced by interrupting
#   the connection, and the app's own background passes (`background`) get longer limits;
# - a free pooled connection is waited for briefly (`POOL_WAIT_SECONDS`), then the call is answered `Busy`;
# - /health and the agents' heartbeats use a small pool of their own (`lifeline_session_factory`) with shorter limits,
#   so a busy app never looks dead.

#: How long one of a request's or a tool call's transactions may wait for its turn to write, and one statement run.
LOCK_TIMEOUT_MS = 5_000
STATEMENT_TIMEOUT_MS = 30_000
#: The same for the app's own background passes (`background`): longer, never unbounded.
BACKGROUND_LOCK_TIMEOUT_MS = 20_000
BACKGROUND_STATEMENT_TIMEOUT_MS = 300_000
#: The shared pool, and how long a call waits for a free connection in it before it is answered `Busy`. It is sized for
#: the work that really is in flight at once: a call holds a connection only while it runs a statement or a short
#: transaction (a wait on a row lock is made in the app first, `browser_pace.lock_mission`, and pages are read with none
#: open), and in the busiest hour that is the night's read and its steps, the three code-first workers, up to ten
#: browser sessions' calls, the five lanes' tool calls, the schedule's and housekeeping's passes and the owner's page
#: loads.
#: 10 + 10 covers them with room.
POOL_SIZE, POOL_OVERFLOW, POOL_WAIT_SECONDS = 10, 10, 10
#: The lifeline pool (/health, heartbeats): small, quick and strict.
LIFELINE_SIZE, LIFELINE_OVERFLOW, LIFELINE_WAIT_SECONDS = 2, 2, 5
LIFELINE_LOCK_TIMEOUT_MS, LIFELINE_STATEMENT_TIMEOUT_MS = 3_000, 5_000

#: The SQLite result codes that mean "busy for a moment", from `sqlite_errorcode` (its low byte): SQLITE_BUSY,
#: SQLITE_LOCKED and SQLITE_INTERRUPT (a statement stopped at its limit).
SQLITE_BUSY, SQLITE_LOCKED, SQLITE_INTERRUPT = 5, 6, 9

_lifeline_engine: AsyncEngine | None = None
_lifeline_sessions: async_sessionmaker[AsyncSession] | None = None


def sqlite_url(path: Path) -> str:
    """The URL of a SQLite file for this app's engines."""
    return f"sqlite+aiosqlite:///{path.as_posix()}"


def _pragmas(busy_ms: int, ceiling_ms: int | None = None) -> Callable[[Any, Any], None]:
    """What every new connection is told: no transaction of the driver's own (`isolation_level = None`: the driver
    would begin one only before a write, so a savepoint opened after reads alone is the outermost transaction and its
    release commits everything; `_guard` begins each transaction itself), WAL (readers never wait for the writer),
    foreign keys on (SQLite leaves them off unless asked on each connection), a lock held by another process waited for
    `busy_ms` before the call is answered busy (`ceiling_ms`, the most `_busy_for` may set later, is `busy_ms` unless
    given), and a sync at each checkpoint rather than each commit (safe in WAL: a
    power cut can lose the last commit, never the file)."""

    def on_connect(dbapi_connection: Any, record: Any) -> None:
        dbapi_connection.isolation_level = None
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA synchronous=NORMAL")
            cursor.execute("PRAGMA foreign_keys=ON")
            if program.PROGRAM != "page":  # the page never analyses: it can ANALYZE under the write lock
                optimize(cursor, OPTIMIZE_OPEN)
            cursor.execute(f"PRAGMA busy_timeout={int(busy_ms)}")
        finally:
            cursor.close()
        _say_opened()
        if record is not None:  # what `_busy_for` compares against, kept in the pooled connection's info
            record.info[_BUSY_BASE] = int(busy_ms if ceiling_ms is None else ceiling_ms)
            record.info[_BUSY_NOW] = int(busy_ms)

    return on_connect


#: `PRAGMA optimize` as SQLite's documentation advises an application: at the open of a long-lived connection, and just
#: before it closes (`_optimize_at_close`). The mask 0x10002 (SQLite 3.46) is "analyse what the planner would use, and
#: look at every table, not only those this connection has queried": a file with no `sqlite_stat1` (a copy, a new
#: install whose tables then grew) is planned by the owner index at a second a call instead of by the id index at
#: milliseconds. Older SQLite takes the plain `optimize`.
#: The page program (`app.program`) never says it, at open or at close; the engine and role `all` do.
OPTIMIZE_OPEN = "PRAGMA optimize=0x10002" if sqlite3.sqlite_version_info >= (3, 46) else "PRAGMA optimize"
OPTIMIZE_CLOSE = "PRAGMA optimize"


#: How many `PRAGMA optimize` ran and how many did not (a writer held the file, or the connection was going away), since
#: the program began: the hour's heartbeat says the change (`work/resources.pages`).
optimize_counts = {"ok": 0, "failed": 0}


def optimize(cursor: Any, statement: str) -> None:
    """Say `statement` (a `PRAGMA optimize`) on `cursor` without ever waiting: its analysis writes `sqlite_stat1`, and a
    writer holding the file answers busy at once, so the connection opens (or closes) and the next one does it. Counts
    the ones that ran beside the ones that did not (`optimize_counts`)."""
    try:
        cursor.execute("PRAGMA busy_timeout=0")
        cursor.execute(statement)
        cursor.fetchall()
        optimize_counts["ok"] += 1
    except Exception:  # sqlite3.Error, or the driver's own when the connection is already going away
        optimize_counts["failed"] += 1
        log.debug("%s did not run", statement, exc_info=True)


#: The places connections were opened from that debug mode has said (`_say_opened`), at most `OPENED_SAYS` of them, and
#: when the last connection was opened (`time.monotonic`).
OPENED_SAYS = 16
_opened_at: set[str] = set()
_opened_last: list[float] = []


def _say_opened() -> None:
    """Debug mode only: one `conn.open` line for each distinct place that opened a connection (the checkout that found
    the pool short), with how many seconds after the connection before it, so the checkout that opens the connection
    that is opened every couple of minutes is named once. Places only (`module:function:line`); never raises."""
    try:
        if not night_log.debug_on():
            return
        now = time.monotonic()
        since = now - _opened_last[-1] if _opened_last else 0.0
        _opened_last[:] = [now]
        place = (_place_of_turn() or "?").split(" < ")[0]
        if place in _opened_at or len(_opened_at) >= OPENED_SAYS:
            return
        _opened_at.add(place)
        night_log.emit_debug("db", "conn.open", at=place, since_s=round(since, 1), program=program.PROGRAM)
    except Exception:
        return


#: Why `PRAGMA optimize` leaves `sqlite_stat1` at old row counts (measured on SQLite 3.49: a table analysed at 100,000
#: rows and grown to 400,000 is left as it was; at 1,100,000 it is analysed): optimize re-analyses a table only when
#: its size has grown about tenfold (or never had statistics), by design, so a table that grows 1.4 times a month
#: (165,265 postings in the statistics against 227,000 in the table) is never refreshed, whoever says it and when.
#: Nothing in it can be set to a smaller ratio, so `refresh_statistics` (the hour tick, once a day) analyses each table
#: itself, one index at a time, each in a short turn of its own.
#: The analysis reads every entry (`ANALYSIS_LIMIT` 0). A sample of 1000 entries (what the daily refresh took until
#: 2026-11-23, and what `PRAGMA optimize` takes) reads the first owner's rows as 1001 per value whatever the table
#: holds, and scales a partial index's row count from the sample: the planner then took slow plans (found when the
#: Where to look list timed out). Measured on a copy of the live file (4.9 GB, 238,000 postings): all 118 indexes in
#: 2.0 s, the slowest one (the postings search index) 0.12 s, so no turn is long.
ANALYSIS_LIMIT = 0


async def statistics_tables() -> list[str]:
    """The tables that have an index, so that statistics matter for them."""
    async with read_session_factory()() as session:
        rows = await session.execute(text("SELECT DISTINCT tbl_name FROM sqlite_master WHERE type = 'index'"))
        return sorted(name for (name,) in rows.all() if not name.startswith("sqlite_"))


async def refresh_statistics(table: str, limit: int = ANALYSIS_LIMIT) -> None:
    """Analyse one table's indexes (`PRAGMA analysis_limit` of `limit`, 0 for every entry), each index in a short write
    turn of its own, and put the connection's limit back. An index that fails is not left half done: the turn is
    rolled back and the error raised."""
    async with read_session_factory()() as session:
        rows = await session.execute(
            text("SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name = :table"),
            {"table": table})
        indexes = sorted(name for (name,) in rows.all())
    for index in indexes:
        async with session_factory()() as session:
            connection = await session.connection()
            quoted = '"' + index.replace('"', '""') + '"'
            try:
                await connection.exec_driver_sql(f"PRAGMA analysis_limit={int(limit)}")
                await connection.exec_driver_sql(f"ANALYZE {quoted}")
            finally:
                await connection.exec_driver_sql("PRAGMA analysis_limit=0")
            await session.commit()


def _optimize_at_close(dbapi_connection: Any, _record: Any) -> None:
    if program.PROGRAM == "page":
        return
    try:
        cursor = dbapi_connection.cursor()
        try:
            optimize(cursor, OPTIMIZE_CLOSE)
        finally:
            cursor.close()
    except Exception:  # a connection already going away: the pool is closing it, and that is all that matters
        log.debug("the connection could not say %s", OPTIMIZE_CLOSE, exc_info=True)


def _new_engine(url: str, size: int, overflow: int, wait: int, busy_ms: int, *, lifeline: bool = False,
                ceiling_ms: int | None = None) -> AsyncEngine:
    if not url.startswith("sqlite+aiosqlite:"):
        raise RuntimeError(
            "the app's database is SQLite, and JOBSEARCH_DATABASE_URL does not name one. An install that still "
            "points at Postgres has not been moved yet: update it to 1.188.0 first (later copiers refuse the old "
            "schema), run `resumebot copy-to-sqlite` there and set JOBSEARCH_DATABASE_URL to the new "
            "sqlite+aiosqlite URL, then update to this version. Nothing was started and no database was made.")
    made = create_async_engine(url, pool_pre_ping=True, pool_size=size, max_overflow=overflow, pool_timeout=wait)
    _time_pool(made.sync_engine.pool)
    event.listen(made.sync_engine, "connect", _pragmas(busy_ms, ceiling_ms))
    event.listen(made.sync_engine, "close", _optimize_at_close)
    _guard(made.sync_engine, str(made.url.database), _lifeline_limits if lifeline else _limits)
    return made


def configure(url: str | None = None) -> AsyncEngine:
    """Point the app at a database (the start does it from the environment; a test hands its own). Replaces any
    earlier engine, and the lifeline engine with it."""
    global _engine, _sessions, _read_sessions, _lifeline_engine, _lifeline_sessions
    from app.jobsearch.work.queue import hook  # noqa: F401 - registers the work queue's session listeners
    url = url or database_url()
    # The shared pool serves the foreground, the brief and the background limits: its connections may wait for the file
    # as long as the longest of them (`_busy_for` sets each transaction's own).
    _engine = _new_engine(url, POOL_SIZE, POOL_OVERFLOW, POOL_WAIT_SECONDS, LOCK_TIMEOUT_MS,
                          ceiling_ms=max(LOCK_TIMEOUT_MS, BACKGROUND_LOCK_TIMEOUT_MS))
    _sessions = async_sessionmaker(_engine, expire_on_commit=False, sync_session_class=AppSession)
    # The same pool and the same turn, with every transaction a reader's (`READ_ONLY` as the engine's own option, so a
    # session that commits and goes on is a reader still).
    _read_sessions = async_sessionmaker(_engine.execution_options(**READ_ONLY), expire_on_commit=False,
                                        sync_session_class=AppSession)
    _lifeline_engine = _new_engine(url, LIFELINE_SIZE, LIFELINE_OVERFLOW, LIFELINE_WAIT_SECONDS,
                                   LIFELINE_LOCK_TIMEOUT_MS, lifeline=True)
    _lifeline_sessions = async_sessionmaker(_lifeline_engine, expire_on_commit=False, sync_session_class=AppSession)
    return _engine


async def dispose() -> None:
    """End of the program: close the pooled connections of both engines, so each says its `OPTIMIZE_CLOSE` before it
    goes (`_optimize_at_close`) and none is left open at exit. An engine used again later opens a new pool."""
    for made in (_engine, _lifeline_engine):
        if made is not None:
            await made.dispose()


def engine() -> AsyncEngine:
    return _engine or configure()


def session_factory() -> async_sessionmaker[AsyncSession]:
    engine()
    assert _sessions is not None
    return _sessions


def read_session_factory() -> async_sessionmaker[AsyncSession]:
    """Sessions on the shared pool whose every transaction is a reader's (`read_only`): they take no turn and, in WAL,
    never wait for the writer, now or after a commit (`release`). For a call that never writes (`ReadSession`, a tool
    registered `reads=True`); a write in one is a bug (`WriteInReader`)."""
    engine()
    assert _read_sessions is not None
    return _read_sessions


def lifeline_session_factory() -> async_sessionmaker[AsyncSession]:
    """Sessions on the lifeline pool: for /health and the agents' heartbeats only, so they answer while the shared pool
    is busy. Its transactions wait 3 seconds for the writer's turn and run a statement 5 seconds at most."""
    engine()
    assert _lifeline_sessions is not None
    return _lifeline_sessions


async def get_session() -> AsyncIterator[AsyncSession]:
    async with session_factory()() as session:
        yield session


async def get_read_session() -> AsyncIterator[AsyncSession]:
    async with read_session_factory()() as session:
        yield session


async def get_lifeline_session() -> AsyncIterator[AsyncSession]:
    async with lifeline_session_factory()() as session:
        yield session


#: A route's session: `async def route(session: Session)`. The route commits; services only flush.
Session = Annotated[AsyncSession, Depends(get_session)]
#: A route's session for a request that never writes (a GET that only shows): its transactions are a reader's, take no
#: turn and never wait for a writer (`read_session_factory`). A route that must write takes `Session`, or its own
#: session for the small write.
ReadSession = Annotated[AsyncSession, Depends(get_read_session)]
#: A heartbeat route's session, on the lifeline pool (`lifeline_session_factory`).
LifelineSession = Annotated[AsyncSession, Depends(get_lifeline_session)]


_stuck_probes: set[asyncio.Task[bool]] = set()


async def _probe() -> bool:
    try:
        async with lifeline_session_factory()() as session:
            await read_only(session)  # a reader takes no turn: /health answers while a writer holds it
            await session.execute(text("SELECT 1"))
        return True
    except Exception:  # any failure means the same thing here
        return False


async def ping(seconds: float = 3.0) -> bool:
    """Whether the database answers a plain query on the lifeline pool within `seconds` (/health). The probe runs as a
    task that is waited for `seconds` and then cancelled without waiting for its cleanup: closing a stuck connection
    waits on its thread, which kept /health past its own timeout (found 2026-12-03)."""
    task = asyncio.ensure_future(_probe())
    done, _ = await asyncio.wait({task}, timeout=seconds)
    if task in done:
        return task.result()
    _stuck_probes.add(task)  # held so it is not collected mid-cleanup
    task.add_done_callback(lambda t: (_stuck_probes.discard(t), t.cancelled() or t.exception()))
    task.cancel()
    return False


@functools.cache
def code_head() -> str:
    """The newest migration the code ships (Alembic's single head), read from the scripts once. It reads files, not the
    database."""
    from alembic.script import ScriptDirectory

    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    head = ScriptDirectory.from_config(cfg).get_current_head()  # typed `str | None` in Alembic
    if head is None:
        raise RuntimeError("the migration scripts have no head")
    return head


async def schema_is_current(seconds: float = 3.0) -> bool:
    """Whether the database is at the code's newest migration: its `alembic_version` holds the code's head and nothing
    else. A read on the lifeline pool, in a reader's transaction: it takes no turn of the file's one writer, creates and
    changes nothing, and is safe from the page program while the engine migrates. False when the table is missing (a
    file the engine has not set up), when the revision differs (behind, or ahead of this code), or when the database
    does not answer within `seconds`. `init_schema` is what migrates, and only the engine calls it."""
    try:
        head = await asyncio.to_thread(code_head)
        async with asyncio.timeout(seconds), lifeline_session_factory()() as session:
            await read_only(session)
            found = (await session.execute(text("SELECT version_num FROM alembic_version"))).scalars().all()
        return list(found) == [head]
    except Exception:  # any failure means "not yet" here
        return False


# --- busy: a lock wait or a statement past its limit, or no free connection --------------------------------------


def is_busy(exc: BaseException | None) -> bool:
    """Whether an error means the database is busy for a moment (the writer's turn not given within its wait, a
    statement past its limit, no pooled connection free in time, or SQLite itself answering busy or locked because
    another process holds the file) rather than a fault. Follows the wrapped causes."""
    seen = 0
    while exc is not None and seen < 8:
        if isinstance(exc, PoolTimeout | Busy):
            return True
        if ((getattr(exc, "sqlite_errorcode", None) or 0) & 0xFF) in (SQLITE_BUSY, SQLITE_LOCKED, SQLITE_INTERRUPT):
            return True
        exc = getattr(exc, "orig", None) or exc.__cause__ or exc.__context__
        seen += 1
    return False


# --- a list of ids as one argument -------------------------------------------------------------------------------


_STORING = sqlite.dialect()


def json_ids(ids: Iterable[object], kind: TypeEngine | None = None) -> str:
    """The ids as one JSON array, each written as the column stores it (`kind`, a uuid column's by default: a uuid is
    stored as its 32 hex digits, a time as its UTC text), for `json_each`: the one argument of a statement for any
    number of ids. A statement of text asks `WHERE id IN (SELECT value FROM json_each(:ids))`; `among` is for a
    column."""
    process = (kind or Uuid()).dialect_impl(_STORING).bind_processor(_STORING)
    return json.dumps([process(i) if process else i for i in ids])


def among(column, ids: Iterable[object]):
    """`column IN (SELECT value FROM json_each(:ids))`: the ids as one JSON argument, so the statement carries one
    argument for any number of ids. An `IN` list carries one for each id, and a database holds a statement to a fixed
    number of arguments (on Postgres, a query over every role that has a copy failed for want of them). The answer is
    the same as for the list. For a list that grows with the owner's data; a short, fixed list may stay an `IN`. The ids
    are written as the column stores them (`json_ids`): a uuid column holds its hex digits, which `json_each` gives back
    as the text they are."""
    each = func.json_each(bindparam("ids", json_ids(ids, column.type), type_=String, unique=True)).table_valued("value")
    return column.in_(select(each.c.value))


# --- background work: longer limits, set on each of its transactions ---------------------------------------------

_background: ContextVar[bool] = ContextVar("db_background", default=False)


@contextlib.contextmanager
def background() -> Iterator[None]:
    """The app's own background work (the schedule, the pipeline's turn, the code-first browser worker, a night's read,
    the start's repairs): its transactions wait `BACKGROUND_LOCK_TIMEOUT_MS` for the writer's turn and its statements
    run `BACKGROUND_STATEMENT_TIMEOUT_MS`. Tasks started inside it inherit it."""
    token = _background.set(True)
    try:
        yield
    finally:
        _background.reset(token)


def background_work[**P, R](fn: Callable[P, Awaitable[R]]) -> Callable[P, Coroutine[Any, Any, R]]:
    """Run a coroutine function as background work (`background`), wherever it is started from."""

    @functools.wraps(fn)
    async def run(*args: P.args, **kwargs: P.kwargs) -> R:
        with background():
            return await fn(*args, **kwargs)

    return run


def in_background() -> bool:
    return _background.get()


# --- named locks: one holder at a time for a name, in this process ----------------------------------------------

#: A lock for each name, with the loop it was made on (a new loop, a test's, begins with free locks).
_named: dict[str, tuple[asyncio.AbstractEventLoop, asyncio.Lock]] = {}
#: In `session.info`: the named locks a session holds until its transaction ends, by name.
_HELD = "db_named_locks"
_LISTENING = "db_named_locks_listening"


def lock_wait_seconds() -> float:
    """How long a call waits for a lock held by another, inside a transaction, before it is told busy: the writer's
    turn too (`LOCK_TIMEOUT_MS`, `BACKGROUND_LOCK_TIMEOUT_MS` for the app's background work)."""
    return (BACKGROUND_LOCK_TIMEOUT_MS if _background.get() else LOCK_TIMEOUT_MS) / 1000


def _lock_named(key: str) -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    held = _named.get(key)
    if held is None or held[0] is not loop:
        held = _named[key] = (loop, asyncio.Lock())
    return held[1]


async def _take(lock: asyncio.Lock, wait: float | None) -> bool:
    """Whether `lock` was taken within `wait` seconds: None waits as long as it takes, 0 takes it only if it is free."""
    if wait is None:
        await lock.acquire()
        return True
    try:
        async with asyncio.timeout(wait):  # a free lock is taken without waiting, so 0 is a try
            await lock.acquire()
    except TimeoutError:
        return False
    return True


@contextlib.asynccontextmanager
async def named_lock(key: str, *, wait: float | None = None, why: str | None = None) -> AsyncIterator[None]:
    """A lock for the name `key`, held for the block: one holder at a time in this process, which holds the database
    (what an advisory lock did across connections). The block may commit, release and open sessions of its own: it holds
    no transaction itself, which is why `wait` may be as long as it takes (the default) and the caller holds nothing
    while it waits. With `wait` seconds, a caller that did not get the lock in that time is told `Busy(why)`; 0 asks
    only for a lock that is free now. For a lock that lasts to the end of a transaction, `transaction_lock`."""
    lock = _lock_named(key)
    if not await _take(lock, wait):
        raise Busy(why or "another call holds this one's turn; nothing was changed, call again in a few seconds")
    try:
        yield
    finally:
        lock.release()


def _let_go_named(session: SyncSession, transaction: Any) -> None:
    """The session's outermost transaction ended: its named locks are let go (a savepoint's end is not that)."""
    if transaction.parent is not None:
        return
    for lock in (session.info.pop(_HELD, None) or {}).values():
        lock.release()


async def transaction_lock(session: AsyncSession, key: str, *, wait: float | None = None) -> bool:
    """The named lock `key`, held until `session`'s transaction ends (a commit, a rollback or closing the session; a
    savepoint's end does not let it go), as Postgres's transaction-level advisory lock was. True when taken; False
    when another session held it past `wait` seconds (default: the lock wait, `lock_wait_seconds`; 0 asks only for a
    lock that is free now), and the caller then skips its turn. A session that holds it takes it again without
    waiting. Taking it begins the session's transaction, which is what the lock lasts to (and a transaction that may
    write holds the writer's turn: two sessions that hold transaction locks are not both in a transaction at once,
    whatever the names, unless one is a reader's: `read_only`).

    The turn first, the lock second: a session whose transaction has no connection yet (`_connected`) is given the
    lock only once it has one, and so, for a writer, the turn. It holds no lock while it waits for its turn, and one
    refused its turn is told `Busy` and holds none. (A lock held without the turn is two calls waiting on each other:
    this one for the turn, the turn's holder for the lock. Seen live, when a start report whose first savepoint had been
    refused the turn was handed `browser_mode:<owner>`.)

    A wait inside a transaction is never as long as it takes: a queue of them behind one slow holder, each holding a
    pooled connection, is what freezes the app. For a wait of that kind take `named_lock` before the
    transaction begins, as the re-gate does. `transaction_lock_or_busy` is this for a call that must not go on without
    it."""
    held: dict[str, asyncio.Lock] = session.info.setdefault(_HELD, {})
    if key in held:
        return True
    lock = _lock_named(key)
    limit = lock_wait_seconds() if wait is None else wait
    taken = await _take(lock, limit)
    if taken and not _connected(session):
        # The lock is free (or came free within the wait), and the session has no turn: it lets the lock go, takes its
        # turn (the transaction the lock lasts to), and only then the lock.
        lock.release()
        await session.connection()
        taken = await _take(lock, limit)
    if not taken:
        if wait != 0:
            log.info("the lock %s was busy past the lock wait, so this turn is skipped", key)
        return False
    held[key] = lock
    if not session.info.get(_LISTENING):
        session.info[_LISTENING] = True
        event.listen(session.sync_session, "after_transaction_end", _let_go_named)
    return True


def _connected(session: AsyncSession) -> bool:
    """Whether `session`'s transaction has its connection, and with it, for a writer, the turn. `in_transaction()` does
    not say so: a transaction begun by a savepoint (`begin_nested`) whose first statement was refused the turn is open
    with no connection and no turn."""
    root: Any = session.sync_session.get_transaction()
    return root is not None and bool(root._connections)


async def transaction_lock_or_busy(session: AsyncSession, key: str, why: str, *, wait: float | None = None) -> None:
    """`transaction_lock`, raising `Busy(why)` when the lock is busy: for a call that must not go on without it. (One
    refused the writer's turn is told `Busy` in the turn's own words.)"""
    if not await transaction_lock(session, key, wait=wait):
        raise Busy(why)


# --- the writer turn: one writer at a time for a file, and a statement runs for a bounded time -------------------

#: What a reader's connection is asked for (`read_only`), as an execution option.
READ_ONLY = {"db_read_only": True}
#: A statement whose verb is one of these writes. The verb is the statement's first word, or, after a `WITH`, the word
#: that follows its common table expressions (`_verb`).
WRITES = ("INSERT", "UPDATE", "DELETE", "REPLACE", "CREATE", "DROP", "ALTER", "VACUUM", "PRAGMA =")
_VERBS = frozenset({"SELECT", "VALUES", "INSERT", "UPDATE", "DELETE", "REPLACE"})
_WORD = re.compile(r"\s+|--[^\n]*|/\*.*?\*/|'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"|`[^`]*`|\[[^\]]*\]|(\w+)|(.)", re.S)


def _verb(statement: str) -> str:
    """The upper-case verb of a statement: its first word, or for a `WITH` the first word outside every bracket that
    is one of `_VERBS` (after the common table expressions), so a CTE-led INSERT, UPDATE or DELETE is seen. A writing
    PRAGMA (one that sets a value with `=`) is named `PRAGMA =`."""
    depth = 0
    first = ""
    for match in _WORD.finditer(statement):
        word, mark = match.group(1), match.group(2)
        if mark:
            depth += (mark == "(") - (mark == ")")
            continue
        if not word:
            continue
        word = word.upper()
        if not first:
            first = word
            if first == "PRAGMA":
                return "PRAGMA =" if "=" in statement else first
            if first != "WITH":
                return first
        elif depth == 0 and word in _VERBS:
            return word
    return first
#: A write made in a reader's transaction raises (`WriteInReader`) instead of being logged once for each statement. The
#: app's test suite turns it on for every test (`tests/conftest.py`), so no GET that writes can land unseen.
strict_readers = False
#: Each `WriteInReader` raised while `strict_readers` is on: the tests fail on one even when the code that met it
#: caught it.
reader_wrote: list[str] = []
_reader_logged: set[str] = set()


class WriteInReader(RuntimeError):
    """A statement that writes was begun in a reader's transaction (`read_only`, `ReadSession`): it holds no turn, so
    it would race the writers (SQLITE_BUSY_SNAPSHOT) instead of taking its turn."""


def _reader_wrote(statement: str) -> None:
    said = " ".join(statement.split())[:160]
    if strict_readers:
        reader_wrote.append(said)
        raise WriteInReader(f"a write in a reader's transaction, which takes no turn: {said}")
    if said not in _reader_logged:
        _reader_logged.add(said)
        log.warning("a write in a reader's transaction (it holds no turn, so it may fail busy): %s", said)
#: Called with the seconds a transaction waited for its turn (taken or not) each time one asks: for
#: tests and for timing the writers' queue.
turn_watchers: list[Callable[[float], None]] = []
#: Called once for each writer's turn when it is over, with the seconds it waited and the seconds it held the turn
#: (None when it was told `Busy` and held nothing): the measurement of the 250 ms write-wait target (`turn_log`).
turn_ends: list[Callable[[float, float | None], None]] = []
#: In a pooled connection's `info` (it outlives each checkout): the turn the connection holds, and the timer that will
#: interrupt the statement it is running.
_TURN = "db_turn"
_TIMER = "db_statement_timer"
#: In the same `info`: (seconds the turn waited, when it was taken) for `turn_ends`.
_TURN_FACTS = "db_turn_facts"
#: Set to `module:function:line` of the code that took the turn while `turn_ends` is being called (None otherwise): the
#: callbacks keep their two arguments and read it here (`turn_log`).
ending_place: str | None = None
#: The same for the turn's function (what the task that took it was doing, `work/functions.py`), the seconds its
#: statements ran and the seconds its `BEGIN IMMEDIATE` waited for the file (another program's turn): read by
#: `work/resources.py`'s ledger, which splits a turn's hold into statement time and idle hold.
ending_function: str | None = None
ending_stmt: float = 0.0
ending_file_wait: float = 0.0
#: How many frames of the app's code name where a turn was taken (`_place_of_turn`).
_PLACE_FRAMES = 4
_NOT_A_PLACE = ("app.db", "app.jobsearch.as_read", "app.jobsearch.off_turn", "app.turn_log",
                "sqlalchemy", "asyncio", "greenlet", "contextlib")
#: In the same `info`: the connection's own busy wait in ms (set at connect) and the one it has now (`_busy_for`).
_BUSY_BASE = "db_busy_base_ms"
_BUSY_NOW = "db_busy_now_ms"
#: In the same `info`: the seconds the turn's statements have run (the cursor hooks), the seconds `BEGIN IMMEDIATE`
#: waited, and when the statement now running began.
_STMT = "db_stmt_s"
_FILE_WAIT = "db_file_wait_s"
_STMT_AT = "db_stmt_at"
#: A writer that waited less than this for its turn in the program keeps the connection's full wait for the file.
TURN_WAIT_COUNTED = 0.25


#: A turn held longer than this (seconds) is logged once, when it ends, with who held it (`_warn_long_hold`).
HOLD_WARN_SECONDS = 2.0
#: How long a note that is only bookkeeping (a check-in note) waits for the turn before it is skipped.
NOTE_LOCK_TIMEOUT_MS = 1_000
#: Who holds the turns this task takes: "mcp jobs.titles_next", "POST /api/v1/agent/heartbeat" and the like, set by
#: `turn_for` where a request, a tool call or a pass begins. Unset, the log names the code that took the turn.
_holder: ContextVar[str | None] = ContextVar("db_turn_holder", default=None)
_brief: ContextVar[bool] = ContextVar("db_brief_wait", default=False)

#: The turn held now, by whom and where, for the line that names the holder behind a refusal: (holder, place, when it
#: was taken on `time.monotonic`). There is one turn for the file in a program, so there is one holder.
_current: tuple[str, str | None, float] | None = None
#: A minute's refusals of the turn (`_Refusals`): the line of the minute is written when the next one begins.
REFUSALS_WINDOW = 60.0
#: The line is a WARNING over this many refusals in a minute, or when the holder at the last refusal had held the turn
#: this many seconds; otherwise it is INFO.
REFUSALS_WARN_COUNT = 20
REFUSALS_WARN_HOLD = 10.0
#: How many places the line names.
REFUSALS_TOP = 5


class _Refusals:
    """What the writers refused their turn in this minute: how many, where each was taken, the holder at the last one
    and the longest wait. `roll` writes the minute's one line (nothing when nothing was refused) once the minute is
    over, and is asked by every refusal and every turn that ends, so no timer is needed; `flush` writes what is open
    (at a stop). Writing a line never raises."""

    def __init__(self) -> None:
        self.began: float | None = None
        self.places: dict[str, int] = {}
        self.total = 0
        self.longest = 0.0
        self.holder: tuple[str, float] | None = None

    def note(self, place: str | None, waited: float, now: float) -> None:
        self.roll(now)
        if self.began is None:
            self.began = now
        self.total += 1
        where = (place or "?").split(" < ")[0]
        if where in self.places or len(self.places) < 64:  # a bounded record
            self.places[where] = self.places.get(where, 0) + 1
        self.longest = max(self.longest, waited)
        held = _current
        self.holder = (held[0], now - held[2]) if held is not None else None

    def roll(self, now: float) -> None:
        if self.began is not None and now - self.began >= REFUSALS_WINDOW:
            self.flush()

    def flush(self) -> None:
        total, places, longest, holder = self.total, self.places, self.longest, self.holder
        self.began, self.places, self.total, self.longest, self.holder = None, {}, 0, 0.0, None
        if not total:
            return
        try:
            top = sorted(places.items(), key=lambda kv: (-kv[1], kv[0]))[:REFUSALS_TOP]
            held_for = holder[1] if holder else 0.0
            loud = total > REFUSALS_WARN_COUNT or held_for >= REFUSALS_WARN_HOLD
            text = night_log.line(
                "turn.refused", refused=str(total), places=",".join(f"{w}={n}" for w, n in top),
                holder=holder[0] if holder else "none", held_s=f"{held_for:.1f}", longest_s=f"{longest:.1f}")
            logging.getLogger(f"{night_log.LOGGER}.db").log(logging.WARNING if loud else logging.INFO, text)
        except Exception:
            return


refusals = _Refusals()


def flush_refusals() -> None:
    """Write the open minute's refusal line now (a program stopping)."""
    refusals.flush()


@contextlib.contextmanager
def turn_for(name: str) -> Iterator[None]:
    """Name what the turns taken in this block belong to (a request, a tool call, a pass), for `_warn_long_hold`."""
    token = _holder.set(name)
    try:
        yield
    finally:
        _holder.reset(token)


@contextlib.contextmanager
def brief_wait() -> Iterator[None]:
    """Transactions begun in this block wait only `NOTE_LOCK_TIMEOUT_MS` for the turn (a note nothing depends on)."""
    token = _brief.set(True)
    try:
        yield
    finally:
        _brief.reset(token)


def _limits() -> tuple[float, float]:
    """(seconds to wait for the writer's turn, seconds a statement may run) of a request, a tool call or, in
    `background`, one of the app's own passes."""
    if _brief.get():
        return NOTE_LOCK_TIMEOUT_MS / 1000, STATEMENT_TIMEOUT_MS / 1000
    if _background.get():
        return BACKGROUND_LOCK_TIMEOUT_MS / 1000, BACKGROUND_STATEMENT_TIMEOUT_MS / 1000
    return LOCK_TIMEOUT_MS / 1000, STATEMENT_TIMEOUT_MS / 1000


def _lifeline_limits() -> tuple[float, float]:
    """The same for the lifeline engine: its own, short."""
    return LIFELINE_LOCK_TIMEOUT_MS / 1000, LIFELINE_STATEMENT_TIMEOUT_MS / 1000


def _place_of_turn() -> str | None:
    """Where the turn is being taken: up to `_PLACE_FRAMES` frames of the app's own code, innermost first, as
    `module:function:line` joined by " < " (the frames outside this file, `turn_log`, SQLAlchemy, asyncio and
    contextlib; a long hold names its holder by them). SQLAlchemy runs its sync code in a greenlet, so the task's own
    frames are those of the greenlet's parent (the stack above this one is only SQLAlchemy's). A short walk of
    `f_back`; with no app frame the first frame outside those modules, None when nothing is found."""
    from greenlet import getcurrent

    here = getcurrent()
    frames = [sys._getframe(1)]
    if here.parent is not None and here.parent.gr_frame is not None:
        frames.append(here.parent.gr_frame)
    found: list[str] = []
    first: str | None = None
    for frame in frames:
        while frame is not None and len(found) < _PLACE_FRAMES:
            name = str(frame.f_globals.get("__name__", ""))
            if not any(name == m or name.startswith(m + ".") for m in _NOT_A_PLACE):
                here_at = f"{name}:{frame.f_code.co_name}:{frame.f_lineno}"
                first = first or here_at
                if name == "app" or name.startswith("app.") or name.startswith("tests"):
                    found.append(here_at)
            frame = frame.f_back
        if found:
            break
    return " < ".join(found) if found else first


def _warn_long_hold(held: float | None, place: str | None, holder: str | None) -> None:
    """One WARNING for a turn held over `HOLD_WARN_SECONDS`: how long, what held it and the code that took it. Every
    other writer queued behind a long hold is told `Busy` after its own wait, and nothing else names the holder."""
    if held is not None and held > HOLD_WARN_SECONDS:
        log.warning("the write turn was held %.1f s by %s (taken at %s); writers queued behind it were told busy",
                    held, holder or "no named call", place or "?")


def _explain_long_hold(held: float | None, place: str | None, holder: str | None, stmt: float,
                       file_wait: float) -> None:
    """Debug mode only (`JOBSEARCH_DEBUG`): for a turn held over `HOLD_WARN_SECONDS`, one line saying what the hold was
    spent on, as far as the turn's own clocks tell (3.0.0, PRD 17.12): waiting for the file's lock (another program's
    turn, a checkpoint or a reader), SQLite running the turn's statements, or neither (the holder's own code, with the
    turn open). Names the holder and the call site. Nothing in normal mode; never raises."""
    try:
        if held is None or held <= HOLD_WARN_SECONDS or not settings.debug:
            return
        waited_on = []
        if file_wait >= 0.25:
            waited_on.append(f"the file lock for {file_wait:.1f} s (another program's turn, a checkpoint or a reader)")
        if stmt >= 0.25:
            waited_on.append(f"SQLite running its statements for {stmt:.1f} s")
        if not waited_on:
            waited_on.append("its own code, with the turn open and no database work")
        log.warning("the write turn held %.1f s by %s (taken at %s) waited on %s", held, holder or "no named call",
                    place or "?", " and ".join(waited_on))
    except Exception:
        return


def _busy_note(reason: str, function: str | None = None) -> None:
    """A writer was refused (`turn_timeout`, `pool_timeout`, `interrupt`, `file_lock`): counted in the night's resource
    ledger by function (`work/resources.py`). Never raises."""
    try:
        from app.jobsearch.work import resources

        resources.busy(reason, function or _function_now())
    except Exception:
        return


#: A wait for a pooled connection longer than this is counted (`work/resources.py`).
POOL_WAIT_COUNTED = 0.25


def _time_pool(pool: Any) -> None:
    """Time the waits for a free pooled connection: the ones past `POOL_WAIT_COUNTED` and the ones that timed out."""
    original = getattr(pool, "_do_get", None)
    if original is None:
        return

    def timed() -> Any:
        began = time.perf_counter()
        timed_out = False
        try:
            return original()
        except PoolTimeout:
            timed_out = True
            raise
        finally:
            waited = time.perf_counter() - began
            if timed_out or waited > POOL_WAIT_COUNTED:
                try:
                    from app.jobsearch.work import resources

                    resources.pool_wait(waited, timed_out=timed_out)
                    if timed_out:
                        _busy_note("pool_timeout")
                except Exception:
                    pass

    pool._do_get = timed


def _function_now() -> str | None:
    """What the task taking a turn is doing (`work/functions.py`), None when that cannot be said. Imported at the first
    use: the module is above this one's layer."""
    try:
        from app.jobsearch.work import functions

        return functions.current()
    except Exception:
        return None


def _end_turn(waited: float, held: float | None, place: str | None, holder: str | None = None,
              function: str | None = None, stmt: float = 0.0, file_wait: float = 0.0) -> None:
    global ending_place, ending_function, ending_stmt, ending_file_wait
    _warn_long_hold(held, place, holder)
    _explain_long_hold(held, place, holder, stmt, file_wait)
    if held is None:
        refusals.note(place, waited, time.monotonic())
    else:
        refusals.roll(time.monotonic())
    ending_place, ending_function, ending_stmt, ending_file_wait = place, function, stmt, file_wait
    try:
        for end in list(turn_ends):
            end(waited, held)
    finally:
        ending_place, ending_function, ending_stmt, ending_file_wait = None, None, 0.0, 0.0


def _let_go_turn(info: dict[str, Any] | None) -> None:
    """Let go of the turn a pooled connection holds (nothing when it holds none). Said more than once for a transaction
    (its commit, its rollback and the connection's return to the pool each say it), it lets go once."""
    lock = info.pop(_TURN, None) if info is not None else None
    facts = info.pop(_TURN_FACTS, None) if info is not None else None
    stmt = info.pop(_STMT, 0.0) if info is not None else 0.0
    file_wait = info.pop(_FILE_WAIT, 0.0) if info is not None else 0.0
    if info is not None:
        info.pop(_STMT_AT, None)
    if lock is not None and lock.locked():
        global _current
        _current = None
        lock.release()
        if facts is not None:
            _end_turn(facts[0], time.perf_counter() - facts[1], facts[2], facts[3], facts[4], stmt, file_wait)


def _disarm(info: dict[str, Any] | None) -> None:
    """Cancel the timer of the statement a pooled connection was running."""
    timer = info.pop(_TIMER, None) if info is not None else None
    if timer is not None:
        timer.cancel()


def _busy_for(conn: Connection, limit: float, waited: float) -> None:
    """Before `BEGIN IMMEDIATE`: the wait for the file (`busy_timeout`) is what is left of `limit` (the wait this
    transaction is given: a call's, a note's or the background's) after the `waited` seconds spent on the program's own
    turn, never under 50 ms and never more than the connection's ceiling. A writer that waited under
    `TURN_WAIT_COUNTED` keeps the whole `limit`. Another program holding the file is what this wait is for (the page
    and the engine take turns through SQLite's own lock)."""
    info = conn.info
    ceiling = info.get(_BUSY_BASE)
    if ceiling is None:  # an engine not made by `_pragmas`
        return
    want = min(ceiling, int(limit * 1000) if waited < TURN_WAIT_COUNTED else max(50, int((limit - waited) * 1000)))
    if info.get(_BUSY_NOW) != want:
        conn.exec_driver_sql(f"PRAGMA busy_timeout={want}")
        info[_BUSY_NOW] = want


def _interrupt(driver: Any) -> None:
    """Stop the statement the driver's connection is running (`sqlite3`'s `interrupt`, safe from any thread)."""
    with contextlib.suppress(Exception):  # the connection may have closed meanwhile
        driver._conn.interrupt()


#: A pooled connection's open `sqlite3` cursors (weakly), under this key in its `info`: the dialect makes a cursor for
#: each statement as a local, closes it after the fetch, and a cancel at an await in between leaves it stepped and never
#: closed, held by the traceback; no one else can reach it (`_track_cursor`).
_CURSORS = "db_cursors"


def _track_cursor(info: dict[str, Any], cursor: Any) -> None:
    """Remember the `sqlite3` cursor under the dialect's cursor a statement is about to use (weakly)."""
    with contextlib.suppress(Exception):
        inner = getattr(getattr(cursor, "_cursor", None), "_cursor", None)
        if isinstance(inner, sqlite3.Cursor):
            seen = info.get(_CURSORS)
            if seen is None:
                seen = info[_CURSORS] = weakref.WeakSet()
            seen.add(inner)


def _roll_back_on_worker(driver: Any, info: Any = None) -> None:
    """Queue, on the driver's own thread (behind what it runs now), the close of every cursor the connection opened and
    a ROLLBACK. A cancel makes SQLAlchemy invalidate the connection without rolling it back, and the close it queues
    leaves the write lock held while a SELECT stepped and never fetched is still referenced (the 6-hour jam of
    2026-12-04). The cursors go first: the interrupt that stopped the statement stays pending while any statement is
    active, and every ROLLBACK is answered "interrupted" until then. Safe from the loop thread; never raises."""
    try:
        conn = driver._conn
        cursors = list((info or {}).get(_CURSORS, ()))

        def roll_back() -> None:
            for cursor in cursors:
                with contextlib.suppress(Exception):
                    cursor.close()
            for _ in range(3):
                try:
                    if not conn.in_transaction:
                        return
                    conn.rollback()
                except Exception:  # interrupted, or the connection has closed meanwhile
                    continue

        driver._tx.put_nowait((None, roll_back))
    except Exception:
        return


def _left_in_transaction(dbapi_connection: Any, when: str, info: Any = None) -> None:
    """A connection that held the turn is let go: if it is still in a transaction, say so and queue its ROLLBACK."""
    driver = getattr(dbapi_connection, "driver_connection", None)
    if driver is not None and _in_transaction(driver):
        log.warning("a connection was let go of the write turn still in a transaction (at %s); rolling it back", when)
        _roll_back_on_worker(driver, info)


def _in_transaction(driver: Any) -> bool:
    try:
        return bool(driver._conn.in_transaction)
    except Exception:  # closed, or not a driver connection
        return False


#: The pool's records, to read the connections' states when writes are refused on the file lock (`watchdog`), and the
#: drivers of connections invalidated (a cancelled statement's), kept weakly so the watchdog can still reach them.
_records: "weakref.WeakSet[Any]" = weakref.WeakSet()
_invalidated: list["weakref.ref[Any]"] = []
_ZOMBIES_KEPT = 64


def _remember_invalidated(driver: Any) -> None:
    with contextlib.suppress(Exception):
        _invalidated.append(weakref.ref(driver))
        del _invalidated[:-_ZOMBIES_KEPT]


# --- the watchdog: a lock that stays held is freed within minutes -------------------------------------------------

#: Every write in this program refused on the file's lock for this long, and the lock is taken to be stuck.
STUCK_AFTER = 120.0
#: After the heal, writes still refused this much later: the program ends and its supervisor starts it again.
STUCK_EXIT_AFTER = 60.0
#: A refusal older than this no longer counts as "still refused".
STUCK_RECENT = 30.0
_wrote_at = time.monotonic()  # the last time a writer's BEGIN IMMEDIATE got the file
_refused_at: float | None = None  # the last refusal on the file's lock since then
_first_refused_at: float | None = None  # the first refusal of the current streak (none gone quiet for STUCK_RECENT)
_healed_at: float | None = None
_exit: Callable[[int], Any] = os._exit  # the test seam


def _note_wrote() -> None:
    global _wrote_at, _refused_at, _first_refused_at, _healed_at
    _wrote_at, _refused_at, _first_refused_at, _healed_at = time.monotonic(), None, None, None


def _note_file_refused() -> None:
    global _refused_at, _first_refused_at
    now = time.monotonic()
    if _refused_at is None or _first_refused_at is None or now - _refused_at > STUCK_RECENT:
        _first_refused_at = now
    _refused_at = now


def _states() -> str:
    """Each pooled connection's state, for the log: `idle` or `out`, and whether it is in a transaction."""
    parts = []
    for record in list(_records):
        try:
            driver = record.driver_connection
        except Exception:
            driver = None
        if driver is not None:
            where = "out" if record.fairy_ref is not None else "idle"
            parts.append(f"{where}:{'tx' if _in_transaction(driver) else '-'}")
    live = [d for d in (ref() for ref in _invalidated) if d is not None]
    parts.extend(f"invalidated:{'tx' if _in_transaction(d) else '-'}" for d in live)
    return ",".join(parts) or "none"


def watchdog(now: float | None = None) -> None:
    """Said every second by the sampler (`work/resources.py`). When every write in this program has been refused on the
    file's lock for `STUCK_AFTER` seconds since the streak's first refusal (not the last write), log the connections'
    states, roll back each idle or invalidated connection still in a transaction and collect garbage (a stepped
    cursor nothing refers to holds the lock until it is freed). Refused still `STUCK_EXIT_AFTER` seconds later, log
    an error and, in the engine (its supervisor starts it again), end the program. Never raises."""
    global _healed_at
    try:
        now = time.monotonic() if now is None else now
        if _refused_at is None or _first_refused_at is None or now - _refused_at > STUCK_RECENT:
            return
        if now - _first_refused_at < STUCK_AFTER:
            return
        if _healed_at is None:
            _healed_at = now
            log.warning("every write has been refused on the file lock for %.0f s; pooled connections: %s; freeing "
                        "what is idle in a transaction", now - _first_refused_at, _states())
            for record in list(_records):
                try:
                    driver = record.driver_connection
                    if driver is not None and record.fairy_ref is None and _in_transaction(driver):
                        _roll_back_on_worker(driver, record.info)
                except Exception:
                    continue
            for ref in list(_invalidated):
                driver = ref()
                if driver is not None and _in_transaction(driver):
                    _roll_back_on_worker(driver)
            gc.collect()
        elif now - _healed_at >= STUCK_EXIT_AFTER and _current is None:
            log.error("writes are still refused on the file lock %.0f s after it was freed; pooled connections: %s",
                      now - _healed_at, _states())
            _healed_at = now
            if program.PROGRAM == "engine":
                logging.shutdown()
                _exit(75)
    except Exception:
        log.debug("the lock watchdog failed", exc_info=True)


def _guard(sync_engine: Any, path: str, limits: Callable[[], tuple[float, float]]) -> None:
    """Put an engine under the writer turn and the statement limit. `path` is the file: every engine on it (the shared
    pool and the lifeline's) shares one turn. `limits` gives (the wait for the turn, the statement limit) in seconds,
    read each time they apply.

    **The turn.** SQLite has one writer. A transaction that begins as a read and writes later can fail at once with
    SQLITE_BUSY_SNAPSHOT (another writer got in between), so every transaction that may write begins `BEGIN IMMEDIATE`,
    and does so holding one `asyncio.Lock` for the file: the writers queue here, in the app, and none is answered busy
    by SQLite. The lock is taken before the `BEGIN` and let go once the commit or the rollback is done (the dialect's
    `do_commit` and `do_rollback`: the connection's own `commit` event comes before the commit, which would let the next
    writer begin while this one still holds the file). A transaction that is not given its turn within the wait is told
    `Busy` and holds nothing, so a queue behind a slow holder cannot hold the pool (the freeze). A session
    that only reads says so (`read_only`): its transaction is a plain `BEGIN`, takes no turn, and in WAL never waits for
    the writer. No network wait is made while the turn is held: `outside_transaction` raises for it, for any open
    transaction.

    **Two programs.** The page and the engine share the file. Between programs SQLite's own write lock is the only
    turn-taker: a writer that finds it held waits in SQLite's busy handler, in the sqlite thread, for what is left of
    the limit after its wait in this program (`_busy_for`), then fails busy (`database is locked`, which `is_busy`
    accepts).

    **The statement limit.** SQLite has no statement timeout, so a timer is set for each statement and, when it fires
    while the statement still runs, interrupts the connection (`sqlite3`'s `interrupt`, safe from another thread: the
    statement stops with SQLITE_INTERRUPT, and an interrupt that arrives between statements is dropped when the next
    begins). The interrupted statement is raised as `Busy`; nothing was changed by it (an interrupted write rolls the
    transaction back)."""
    key = f"\0turn:{path}"

    @event.listens_for(sync_engine, "begin")
    def begin(conn: Connection) -> None:
        if conn.get_execution_options().get("db_read_only"):
            conn.exec_driver_sql("BEGIN")
            return
        _nested_writer()
        lock = _lock_named(key)
        asked = time.perf_counter()
        limit = limits()[0]
        taken = await_only(_take(lock, limit))
        waited = time.perf_counter() - asked
        for watch in list(turn_watchers):
            watch(waited)
        place, holder, function = _place_of_turn(), _holder.get(), _function_now()
        if not taken:
            _end_turn(waited, None, place, function=function)
            _busy_note("turn_timeout", function)
            raise Busy("another call is writing and this one's turn did not come in time; nothing was changed, "
                       "call again in a few seconds")
        conn.info[_TURN] = lock
        conn.info[_TURN_FACTS] = (waited, time.perf_counter(), place, holder, function)
        global _current
        _current = (holder or (place or "no named call").split(" < ")[0], place, time.monotonic())
        try:
            _busy_for(conn, limit, waited)
            asked_file = time.perf_counter()
            conn.exec_driver_sql("BEGIN IMMEDIATE")
            conn.info[_FILE_WAIT] = time.perf_counter() - asked_file  # the wait for the other program's turn
            _note_wrote()
            conn.info[_STMT] = 0.0  # the statement time of the turn begins after its BEGIN
        except BaseException:
            _let_go_turn(conn.info)
            raise

    def let_go_after(ended: Callable[[Any], None]) -> Callable[[Any], None]:
        def run(dbapi_connection: Any) -> None:
            try:
                ended(dbapi_connection)
            finally:
                try:
                    info = dbapi_connection.info
                except NotImplementedError:  # the engine's first-connect check, on a connection not yet pooled
                    info = None
                if info is not None and _TURN in info:
                    _left_in_transaction(dbapi_connection, "its commit or rollback", info)
                _let_go_turn(info)

        return run

    for name in ("do_commit", "do_rollback"):
        setattr(sync_engine.dialect, name, let_go_after(getattr(sync_engine.dialect, name)))

    @event.listens_for(sync_engine.pool, "checkin")
    def returned(dbapi_connection: Any, record: Any) -> None:  # whatever way the transaction ended, it is over now
        if record is not None:
            if _TURN in record.info:
                _left_in_transaction(dbapi_connection, "its return to the pool", record.info)
            _let_go_turn(record.info)
            _disarm(record.info)

    @event.listens_for(sync_engine.pool, "connect")
    def pooled(_dbapi_connection: Any, record: Any) -> None:
        with contextlib.suppress(Exception):
            _records.add(record)

    @event.listens_for(sync_engine.pool, "invalidate")
    def invalidated(dbapi_connection: Any, record: Any, _exception: Any) -> None:
        # Rolled back before the close the pool queues, and the turn (let go at checkin, after this) is not let go
        # while the file's lock is still held.
        driver = getattr(dbapi_connection, "driver_connection", None)
        if driver is not None:
            _roll_back_on_worker(driver, getattr(record, "info", None))
            _remember_invalidated(driver)

    @event.listens_for(sync_engine, "before_cursor_execute")
    def arm(conn: Connection, cursor: Any, statement: str, *_: Any) -> None:
        if conn.get_execution_options().get("db_read_only") and _verb(statement) in WRITES:
            _reader_wrote(statement)
        info = conn.info
        _disarm(info)
        _track_cursor(info, cursor)
        info[_STMT_AT] = time.perf_counter()
        driver = conn.connection.driver_connection
        if driver is None:
            return

        def interrupt() -> None:
            info.pop(_TIMER, None)
            _interrupt(driver)

        info[_TIMER] = asyncio.get_running_loop().call_later(limits()[1], interrupt)

    @event.listens_for(sync_engine, "after_cursor_execute")
    def done(conn: Connection, *_: Any) -> None:
        _disarm(conn.info)
        began = conn.info.pop(_STMT_AT, None)
        if began is not None:
            conn.info[_STMT] = conn.info.get(_STMT, 0.0) + (time.perf_counter() - began)

    @event.listens_for(sync_engine, "handle_error")
    def interrupted(context: Any) -> Exception | None:
        if context.connection is not None:
            _disarm(context.connection.info)
            if isinstance(context.original_exception, asyncio.CancelledError):
                # The caller gave up on the statement, but the driver's thread is still running it, holding the file's
                # write lock and the turn, and the rollback queues behind it: with its timer disarmed it would run to
                # its end, however long. Stop it now (a connection with nothing running ignores the interrupt).
                driver = context.connection.connection.driver_connection
                _interrupt(driver)
                _roll_back_on_worker(driver, context.connection.connection.info)  # it is invalidated without one
        code = (getattr(context.original_exception, "sqlite_errorcode", None) or 0) & 0xFF
        if code in (SQLITE_BUSY, SQLITE_LOCKED):
            _busy_note("file_lock")
            _note_file_refused()
        if code == SQLITE_INTERRUPT:
            _busy_note("interrupt")
            return Busy("a statement ran past its time limit and was stopped; nothing was changed, call again in a "
                        "few seconds")
        return None


async def read_only(session: AsyncSession) -> None:
    """Make `session` a reader's: its transaction takes no turn and begins a plain `BEGIN` (a snapshot of the file as it
    was last committed, which a writer holding the turn does not disturb). For a session that reads and never writes
    (/health, a page that only shows); a write in it is the bug it was, and may fail as SQLITE_BUSY_SNAPSHOT. It holds
    for the session's current transaction (its next, after a commit, is a writer's again). Called before the session's
    first statement: its transaction has begun otherwise, and `RuntimeError` says so."""
    if session.in_transaction():
        raise RuntimeError("read_only is said before a session's first statement: its transaction has begun")
    await session.connection(execution_options=READ_ONLY)


def is_reader(session: AsyncSession) -> bool:
    """Whether `session` came from `read_session_factory` (`ReadSession`): every transaction of it is a reader's. The
    board reads the stored order as it stands when it is handed one of these, and settles it first, in the session it
    was handed, when it is not (`row._settle_order`)."""
    return bool(session.get_bind().get_execution_options().get("db_read_only"))


# --- open transactions: how long each is held, and no network I/O inside one ------------------------------------

_BEGAN = "db_began"
#: The same for a reader's transaction: the code that began it (`_place_of_turn`), kept while `read_place_wanted`.
_READ_PLACE = "db_read_place"
#: The sessions this task (and the tasks it started) began a transaction in, as weak references.
_open: ContextVar[tuple[weakref.ref, ...]] = ContextVar("db_open_sessions", default=())
#: Called with (seconds held, session) when a session's transaction ends: the tests' watch on long transactions.
watchers: list[Callable[[float, Any], None]] = []
#: A reader's transaction held longer than this (seconds) has its place said to the `watchers`
#: (`ending_read_place`), when one of them asked (`read_place_wanted`).
READ_PLACE_SECONDS = 0.05
#: Who asked for the places of slow readers (a debug-mode measurement: the stack is walked as each reader's
#: transaction begins, since one left without a commit is ended by SQLAlchemy in a task with no frame of the app).
read_place_wanted: set[str] = set()
#: Set to `module:function:line` of the code that began a slow reader's transaction while `watchers` are being called
#: (None otherwise, and for a writer or a quick reader): places only, never a statement or a row.
ending_read_place: str | None = None
#: Network I/O inside an open transaction raises (`IoInTransaction`) instead of being logged once per place. The app's
#: test suite turns it on for every test (`tests/conftest.py`), so no new network read inside a transaction can land.
strict_io = False
#: Each `IoInTransaction` raised while `strict_io` is on, with where: the tests fail on one even when the code that met
#: it caught it as a site that did not answer.
io_caught: list[str] = []
_io_logged: set[tuple[str, int]] = set()


class IoInTransaction(RuntimeError):
    """Network I/O was begun while this task held a database transaction open (`strict_io`)."""


#: A writer's transaction begun while this task already holds the writer's turn in another session raises
#: (`NestedWriter`) instead of waiting for a turn that only this task's first transaction could give back, and then
#: being told `Busy`. The app's test suite turns it on for every test (`tests/conftest.py`).
strict_nested = False
#: Each `NestedWriter` raised while `strict_nested` is on, with where: the tests fail on one even when the code that met
#: it caught it.
nested_caught: list[str] = []
_nested_logged: set[tuple[str, int]] = set()
#: In `session.info`: the task whose session's transaction holds the writer's turn (it began `BEGIN IMMEDIATE`).
_HOLDS = "db_holds_turn"


class NestedWriter(RuntimeError):
    """A writer's transaction was begun while this task held the writer's turn in another session: the second waits for
    a turn the first (this same task, which is waiting for the second) would have to give back. Commit or release the
    first before the second begins (`release`), or read in a reader's session (`read_session_factory`)."""


def _awaiting_frames() -> list[tuple[Path, int]]:
    """The (file, line) of the coroutines this task is inside, outermost first. SQLAlchemy runs its sync code in a
    greenlet, whose own stack holds only SQLAlchemy's frames; the task's are those of the greenlet it switches back
    to."""
    from greenlet import getcurrent

    parent = getcurrent().parent
    frame = parent.gr_frame if parent is not None else None
    found: list[tuple[Path, int]] = []
    while frame is not None:
        found.append((Path(frame.f_code.co_filename), frame.f_lineno))
        frame = frame.f_back
    return found[::-1]


def _nested_writer() -> None:
    """A writer is about to ask for its turn: say so when this very task holds it already in another session. (A task
    that inherited the transaction's context from the one that started it is not this task: it waits for the first to
    end, which is not waiting for it, unless the first awaits it, which is not seen here.)"""
    here = asyncio.current_task()
    if here is None:
        return
    holders = [s for r in _open.get() if (s := r()) is not None and s.info.get(_HOLDS) is here]
    if not holders:
        return
    inside = [(name, line) for name, line in _awaiting_frames()
              if BACKEND_DIR in name.parents and name.name != "db.py"]  # outermost first
    site = ("?", 0)
    if inside:
        name, line = inside[-1]
        site = (name.relative_to(BACKEND_DIR).as_posix(), line)
    chain = [f"{name.name}:{line}" for name, line in inside]
    said = f"a second writer inside a writer's transaction (at {site[0]}:{site[1]}; via {' < '.join(chain[::-1])})"
    if strict_nested:
        nested_caught.append(said)
        raise NestedWriter(said)
    if site not in _nested_logged:
        _nested_logged.add(site)
        log.warning("%s: it waits for a turn its own task holds, and is told busy; release or commit the first "
                    "transaction before the second begins (db.release)", said)


class AppSession(SyncSession):
    """The app's sessions: every transaction notes when it began (`watchers`, `in_transaction`). Its limits are the
    engine's (`_guard`)."""


@event.listens_for(AppSession, "after_begin")
def _began(session: SyncSession, transaction: Any, connection: Any) -> None:
    if _BEGAN in session.info:
        return
    session.info[_BEGAN] = time.monotonic()
    if connection.info.get(_TURN) is not None:
        session.info[_HOLDS] = asyncio.current_task()
    if read_place_wanted and connection.get_execution_options().get("db_read_only"):
        try:
            session.info[_READ_PLACE] = _place_of_turn()
        except Exception:  # a measurement never stops a read
            pass
    live = tuple(r for r in _open.get() if (s := r()) is not None and _BEGAN in s.info)
    _open.set((*live, weakref.ref(session)))


@event.listens_for(AppSession, "after_transaction_end")
def _ended(session: SyncSession, transaction: Any) -> None:
    if transaction.parent is not None:
        return
    session.info.pop(_HOLDS, None)
    began, place = session.info.pop(_BEGAN, None), session.info.pop(_READ_PLACE, None)
    if began is None:
        return
    held = time.monotonic() - began
    global ending_read_place
    ending_read_place = place if held >= READ_PLACE_SECONDS else None
    try:
        for watch in list(watchers):
            watch(held, session)
    finally:
        ending_read_place = None


def detached() -> contextvars.Context:
    """A copy of this task's context in which it holds no transaction: for a read started to run beside this task's own
    database work (`postings.finished_first`), which holds none of this task's transactions open however long it
    takes. The task that starts it must not wait for it inside a transaction (it releases first: `release`)."""
    context = contextvars.copy_context()
    context.run(_open.set, ())
    return context


def in_transaction() -> bool:
    """Whether this task (or the task that started it) holds a database transaction open now."""
    return any((s := r()) is not None and _BEGAN in s.info for r in _open.get())


#: Why network I/O inside this task's transaction is held knowingly (`io_held_knowingly`), or None.
_known_io: ContextVar[str | None] = ContextVar("db_known_io", default=None)


@contextlib.contextmanager
def io_held_knowingly(why: str) -> Iterator[None]:
    """Inside the block a network read inside the transaction is allowed, for `why`: a path whose transaction must stay
    whole across a read it cannot do first (each use says why, and is a debt). Logged once for each place, never
    raised."""
    token = _known_io.set(why)
    try:
        yield
    finally:
        _known_io.reset(token)


def outside_transaction(what: str) -> None:
    """Network I/O is about to begin (`what`): it must not be inside an open transaction, which would hold its row locks
    and its pooled connection for as long as the far side takes. Logged once for each place in the code that does it
    (with where), or raised when `strict_io` is on. Use `read_fetch_write` to keep the rule."""
    if not in_transaction():
        return
    what = night_log.scrub(what)  # a URL in it keeps its host only: a query string may hold a key or the owner's words
    site = ("?", 0)
    for frame in reversed(traceback.extract_stack()[:-1]):  # the first caller outside this module and the fetcher
        name = Path(frame.filename)
        if name.name not in ("db.py", "polite.py"):
            shown = name.relative_to(BACKEND_DIR) if BACKEND_DIR in name.parents else name
            site = (shown.as_posix(), frame.lineno or 0)
            break
    if strict_io and _known_io.get() is None:
        chain = [f"{Path(f.filename).name}:{f.lineno}" for f in traceback.extract_stack()[:-1]
                 if (BACKEND_DIR / "app") in Path(f.filename).parents and Path(f.filename).name != "db.py"]
        said = f"{what} inside an open database transaction (at {site[0]}:{site[1]}; via {' < '.join(chain[::-1])})"
        io_caught.append(said)
        raise IoInTransaction(said)
    if site not in _io_logged:
        _io_logged.add(site)
        log.warning("network I/O inside an open database transaction (%s, at %s:%s): read, close the session, fetch, "
                    "then write in a new one (db.read_fetch_write)", what, *site)


def after_commit(session: AsyncSession, then: Callable[[], object]) -> None:
    """Call `then()` once this session's transaction has committed (to start work that must see what it wrote, outside
    it). A rollback calls nothing, and nor does a later commit of the same session."""
    done = False

    def committed(_session: SyncSession) -> None:
        nonlocal done
        if not done:
            done = True
            then()

    def ended(_session: SyncSession, transaction: Any) -> None:
        nonlocal done
        if transaction.parent is None:
            done = True

    event.listen(session.sync_session, "after_commit", committed)
    event.listen(session.sync_session, "after_transaction_end", ended)


#: What the task is inside that keeps its transaction whole (a process engine's call: `holding`), or None.
_holding: ContextVar[str | None] = ContextVar("db_holding", default=None)


@contextlib.contextmanager
def holding(what: str) -> Iterator[None]:
    """Inside the block the transaction must stay whole (`what`: a call of the process engine, which locks the
    instance's row and moves its token around the step's action): `release` refuses, and `can_release` says no."""
    token = _holding.set(what)
    try:
        yield
    finally:
        _holding.reset(token)


def can_release(session: AsyncSession) -> bool:
    """Whether `release` may end `session`'s transaction here: not inside a savepoint, nor inside `holding`."""
    return _holding.get() is None and not session.in_nested_transaction()


async def release(session: AsyncSession) -> None:
    """End `session`'s transaction before slow work (a page read, a mail read, a wait on the browser): what it has done
    so far is committed, the writer's turn and its locks are let go and its pooled connection is handed back. The
    objects it loaded stay readable (`expire_on_commit` is off) and its next statement begins a fresh, short
    transaction, which must look again at a row it changes (another transaction may have changed it meanwhile). Nothing
    when no transaction is open.

    The owner of a request or a pass may call it between its steps, and so may a service that does slow work (the rule
    in the project rules: a transaction is held only for its database work). Never inside a savepoint (`begin_nested`)
    or a
    process engine's call (`holding`): each is part of a bigger whole, which raises here rather than being committed by
    half. Work that runs inside one (a process step) has its reads done before it begins (`polite.read_ahead`)."""
    if not can_release(session):
        raise RuntimeError(f"a transaction is released inside {_holding.get() or 'a savepoint'}: read ahead of it "
                           "instead (polite.read_ahead)")
    if session.in_transaction():
        await session.commit()


async def release_if_free(session: AsyncSession) -> bool:
    """`release` where it may be (`can_release`), for a loop that reads the network and is called both by the owner of
    its transaction and from inside a process step. True when the transaction was released (or none was open)."""
    if not can_release(session):
        return False
    await release(session)
    return True


async def read_fetch_write[A, B, C](
    read: Callable[[AsyncSession], Awaitable[A]], fetch: Callable[[A], Awaitable[B]],
    write: Callable[[AsyncSession, B], Awaitable[C]],
) -> C:
    """The shape for work that reads the network between database work: `read` in a reader's session that is closed
    (`read_session_factory`: it takes no turn of the file's one writer, where a writer's session began `BEGIN
    IMMEDIATE` at its first statement and held the turn for the whole read), then `fetch` with no transaction and no
    pooled connection held, then `write` in a new writer's session that is committed. `read` therefore only reads, and
    what it returns is plain values or rows whose loaded columns are used (a reader's rows are detached when it closes).
    `write` must look again at what it changes (the rows may have moved while the far side answered)."""
    async with read_session_factory()() as session:
        planned = await read(session)
        await session.commit()
    fetched = await fetch(planned)
    async with session_factory()() as session:
        done = await write(session, fetched)
        await session.commit()
    return done


def _upgrade(url: str, revision: str) -> None:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    cfg.attributes["url"] = url
    command.upgrade(cfg, revision)


def is_empty(connection: Connection) -> bool:
    """Whether the database has no table at all: a file just made."""
    return not inspect(connection).get_table_names()


def register_models() -> None:
    """Import every module that puts a table on a metadata: the one list that `create_schema`, `init_schema` and the
    migration environment (`migrations/env.py`) each called by hand, so a new model module is named once."""
    from process_engine import models as proc_models  # noqa: F401 - the engine's tables, on its own metadata

    from app.jobsearch import models  # noqa: F401 - registers the tables
    from app.models import agent, handout, work  # noqa: F401
    from app.sites import models as site_models  # noqa: F401


def create_schema(connection: Connection) -> None:
    """Make every table this app owns from the models, as the schema at head, then the triggers that keep the stored
    order current (`pipeline/queue_triggers.py`: they name tables, so they come after). The engine's tables first: the
    app's refer to them. The process engine's shadow, mode and gate tables are not this app's, so they are not made."""
    from process_engine.base import Base as EngineBase

    from app.database import Base
    from app.jobsearch.pipeline import queue_triggers

    register_models()
    for metadata in (EngineBase.metadata, Base.metadata):
        metadata.create_all(connection, tables=[t for t in metadata.sorted_tables if t.name in OWNED_TABLES])
    queue_triggers.make(connection)


async def init_schema(bind: AsyncEngine | None = None, revision: str = "head") -> None:
    """Bring the database to the current schema (Alembic `upgrade head`). Safe to run on every start: an empty file is
    made by `create_schema` from the models and stamped at head, and only migrations written after that run."""
    register_models()
    target = bind or engine()
    url = target.url.render_as_string(hide_password=False)
    # Alembic's env runs its own event loop; do that off this one.
    await asyncio.to_thread(_upgrade, url, revision)
