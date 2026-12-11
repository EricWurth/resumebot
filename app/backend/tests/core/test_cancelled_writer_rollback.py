"""A writer cancelled mid-statement always frees the file's write lock (the 6-hour database jam of 2026-12-04).

A cancel is treated by SQLAlchemy as a lost connection: it invalidates the connection and never rolls it back, and the
dialect's terminate only queues a close. A `BEGIN IMMEDIATE` transaction whose SELECT had been stepped and not fetched
kept SQLite's write lock after `close()` for as long as that cursor lived. docs/PRD.md 25.14 (the turn)."""

import asyncio
import sqlite3
import time

import aiosqlite
import pytest
from sqlalchemy import text

from app import db
from tests.core.test_sqlite_writer_turn import let_go, made_on


@pytest.fixture
async def engine(tmp_path):
    path = tmp_path / "cancel.db"
    await made_on(path)
    yield path
    await let_go()


def _second_writer_begins(path, seconds: float) -> float:
    """How long another connection's `BEGIN IMMEDIATE` took (it fails when the lock is still held after `seconds`)."""
    other = sqlite3.connect(path, timeout=seconds, isolation_level=None)
    began = time.perf_counter()
    try:
        other.execute("BEGIN IMMEDIATE")
        return time.perf_counter() - began
    finally:
        other.close()


async def test_a_writer_cancelled_with_an_unfetched_select_frees_the_file_lock(engine, monkeypatch):
    """The cancel lands at the await after the driver's execute (which stepped the first row) and before the fetch and
    the close, so the dialect's local cursor stays stepped, and something refers to it (here the exception's traceback,
    in the jam a task or a log)."""
    kept = []
    fetch, execute = aiosqlite.Cursor.fetchall, aiosqlite.Cursor.execute

    async def noted(self, sql, *args, **kwargs):
        self.sql = sql
        return await execute(self, sql, *args, **kwargs)

    async def cancelled(self, *args, **kwargs):
        if "FROM notes" in getattr(self, "sql", ""):
            raise asyncio.CancelledError
        return await fetch(self, *args, **kwargs)

    monkeypatch.setattr(aiosqlite.Cursor, "execute", noted)
    monkeypatch.setattr(aiosqlite.Cursor, "fetchall", cancelled)

    async def writer() -> None:
        async with db.session_factory()() as session:
            await session.execute(text("INSERT INTO notes (body) VALUES ('a')"))
            try:
                await session.execute(text("SELECT * FROM notes"))
            except asyncio.CancelledError as cancel:
                kept.append(cancel)  # its traceback holds the frame, and the frame the cursor
                raise

    with pytest.raises(asyncio.CancelledError):
        await asyncio.create_task(writer())
    assert kept
    waited = await asyncio.to_thread(_second_writer_begins, engine, 1.0)
    assert waited < 1.0


@pytest.fixture
def stuck(monkeypatch):
    """The watchdog's state made fresh, with its exit recorded instead of taken."""
    ended = []
    monkeypatch.setattr(db, "_exit", ended.append)
    monkeypatch.setattr(db, "_wrote_at", 0.0)
    monkeypatch.setattr(db, "_refused_at", None)
    monkeypatch.setattr(db, "_first_refused_at", None, raising=False)
    monkeypatch.setattr(db, "_healed_at", None)
    monkeypatch.setattr(db.program, "PROGRAM", "engine")
    return ended


def test_the_watchdog_does_nothing_while_writes_are_not_refused_on_the_file_lock(stuck):
    db.watchdog(now=500.0)
    assert db._healed_at is None
    assert stuck == []


def _refuse(monkeypatch, at):
    """A refusal on the file's lock at the time `at`, noted the way the guard notes it."""
    monkeypatch.setattr(db.time, "monotonic", lambda: at)
    db._note_file_refused()


def test_the_watchdog_times_two_minutes_from_the_first_refusal_not_from_the_last_write(stuck, monkeypatch):
    # idle for 10 minutes with no write, then the first refusal: nothing is stuck yet
    _refuse(monkeypatch, 600.0)
    db.watchdog(now=600.0)
    assert db._healed_at is None
    for at in (630.0, 660.0, 690.0, 719.0):
        _refuse(monkeypatch, at)
        db.watchdog(now=at)
        assert db._healed_at is None and stuck == []
    _refuse(monkeypatch, 720.0)
    db.watchdog(now=720.0)
    assert db._healed_at == 720.0


def test_a_refusal_streak_that_went_quiet_starts_again(stuck, monkeypatch):
    _refuse(monkeypatch, 10.0)
    _refuse(monkeypatch, 100.0)  # 90 s after the last refusal: a new streak
    db.watchdog(now=100.0)
    assert db._first_refused_at == 100.0 and db._healed_at is None


def test_the_watchdog_heals_once_after_two_minutes_of_refusals_and_ends_the_engine_a_minute_later(stuck, monkeypatch):
    monkeypatch.setattr(db, "_first_refused_at", 0.0)
    monkeypatch.setattr(db, "_refused_at", 119.0)
    db.watchdog(now=119.0)  # under two minutes since the last write
    assert db._healed_at is None
    monkeypatch.setattr(db, "_refused_at", 125.0)
    db.watchdog(now=125.0)
    assert db._healed_at == 125.0 and stuck == []
    monkeypatch.setattr(db, "_refused_at", 180.0)
    db.watchdog(now=180.0)  # 55 s after the heal
    assert stuck == []
    monkeypatch.setattr(db, "_refused_at", 186.0)
    db.watchdog(now=186.0)
    assert stuck == [75]


def test_the_watchdog_ends_nothing_in_the_page_program_and_a_refusal_gone_quiet_ends_nothing(stuck, monkeypatch):
    monkeypatch.setattr(db.program, "PROGRAM", "page")
    monkeypatch.setattr(db, "_first_refused_at", 0.0)
    monkeypatch.setattr(db, "_refused_at", 125.0)
    db.watchdog(now=125.0)
    db.watchdog(now=200.0)  # the refusal is 75 s old: not still refused
    assert stuck == []
    monkeypatch.setattr(db, "_refused_at", 190.0)
    db.watchdog(now=190.0)
    assert stuck == []  # the page is not ended


def test_a_write_that_gets_the_file_clears_the_watchdog(stuck, monkeypatch):
    monkeypatch.setattr(db, "_first_refused_at", 0.0)
    monkeypatch.setattr(db, "_refused_at", 125.0)
    db.watchdog(now=125.0)
    db._note_wrote()
    assert db._refused_at is None and db._first_refused_at is None and db._healed_at is None
