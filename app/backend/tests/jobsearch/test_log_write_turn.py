"""The write turn's refusals and the restart ledger (lane log-write-turn): the minute's one line of refusals naming the
top places and the holder, the names `turn_for` gives the schedule pass and the work queue, the stop ledger of what was
in flight and handed back, and the restart line with the seconds not serving.
Fakes only: log lines are read from a handler on the night logger; the files are in a temp folder."""

import asyncio
import logging

import pytest
from sqlalchemy import text

from app import db, night_log, program, stopping
from app.errors import Busy
from app.jobsearch import main
from app.jobsearch.browser import code as browser_code
from app.jobsearch.loops import schedule, startup
from app.jobsearch.work.queue import loop as queue_loop
from app.settings import settings
from app.sites import asks
from tests.support import OWNER


class Lines(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.INFO)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)

    def text(self) -> str:
        return "\n".join(r.getMessage() for r in self.records)


@pytest.fixture
def night(monkeypatch):
    logger = logging.getLogger(night_log.LOGGER)
    handler = Lines()
    logger.addHandler(handler)
    monkeypatch.setattr(logger, "level", logging.INFO)
    yield handler
    logger.removeHandler(handler)


# --- the minute's refusals ----------------------------------------------------------------------------------------


def test_a_minutes_refusals_are_one_line_naming_the_top_places_and_the_holder(night, monkeypatch):
    monkeypatch.setattr(db, "_current", ("POST /api/v1/agent/heartbeat", "app.a:f:1", 100.0))
    r = db._Refusals()
    for place in ["app.x:one:1 < app.y:z:2"] * 3 + ["app.x:two:9"] * 2 + [f"app.p:{n}:1" for n in range(6)]:
        r.note(place, 2.5, 105.0)
    r.note("app.x:two:9", 7.25, 110.0)
    assert night.records == [], "a line was written before the minute was over"
    r.roll(170.0)
    assert len(night.records) == 1
    said = night.text()
    assert said.startswith("turn.refused") and "refused=12" in said
    assert "app.x:one:1=3" in said and "app.x:two:9=3" in said  # innermost place of each; the busiest first
    assert said.count("=") < 30 and said.split("places=")[1].split(" ")[0].count(",") == db.REFUSALS_TOP - 1
    assert 'holder="POST /api/v1/agent/heartbeat"' in said and "held_s=10.0" in said and "longest_s=7.2" in said
    r.roll(300.0)
    assert len(night.records) == 1, "an empty minute wrote a line"


def test_the_line_is_a_warning_over_twenty_refusals_or_a_ten_second_holder(night, monkeypatch):
    monkeypatch.setattr(db, "_current", None)
    r = db._Refusals()
    for _ in range(db.REFUSALS_WARN_COUNT):
        r.note("app.q:w:1", 0.1, 0.0)
    r.flush()
    assert night.records[-1].levelno == logging.INFO and "holder=none" in night.records[-1].getMessage()
    for _ in range(db.REFUSALS_WARN_COUNT + 1):
        r.note("app.q:w:1", 0.1, 0.0)
    r.flush()
    assert night.records[-1].levelno == logging.WARNING
    monkeypatch.setattr(db, "_current", ("slow call", "app.a:f:1", 0.0))
    r.note("app.q:w:1", 0.1, db.REFUSALS_WARN_HOLD + 1)
    r.flush()
    assert night.records[-1].levelno == logging.WARNING


def test_a_failing_log_never_raises(monkeypatch):
    monkeypatch.setattr(night_log, "line", lambda *a, **k: 1 / 0)
    r = db._Refusals()
    r.note("app.q:w:1", 0.1, 0.0)
    r.flush()  # no raise


async def test_a_real_refusal_is_counted_with_the_holder_that_caused_it(tmp_path, monkeypatch, night):
    monkeypatch.setattr(db, "LOCK_TIMEOUT_MS", 100)
    monkeypatch.setattr(db, "refusals", db._Refusals())
    made = db.configure(db.sqlite_url(tmp_path / "t.db"))
    try:
        async with made.begin() as conn:
            await conn.execute(text("CREATE TABLE notes (id INTEGER PRIMARY KEY, body TEXT NOT NULL)"))

        async def waiting() -> None:
            async with db.session_factory()() as session:
                await session.execute(text("INSERT INTO notes (body) VALUES ('never')"))

        with db.turn_for("mcp jobs.slow"):
            async with db.session_factory()() as holder:
                await holder.execute(text("INSERT INTO notes (body) VALUES ('held')"))
                with pytest.raises(Busy):
                    await asyncio.create_task(waiting())
                await holder.commit()
        db.flush_refusals()
    finally:
        await db.engine().dispose()
        db._engine = db._sessions = db._lifeline_engine = db._lifeline_sessions = None
    said = night.text()
    assert "turn.refused" in said and "refused=1" in said and 'holder="mcp jobs.slow"' in said
    assert "test_log_write_turn:waiting" in said, "the place that was refused was not named"
    assert db._current is None, "a turn let go is still named as held"


# --- the names turn_for gives -------------------------------------------------------------------------------------


async def test_a_task_made_inside_turn_for_keeps_the_name_after_the_block():
    seen: list[str | None] = []

    async def work() -> None:
        seen.append(db._holder.get())

    with db.turn_for("schedule pass"):
        task = asyncio.create_task(work())
    await task
    assert seen == ["schedule pass"] and db._holder.get() is None


async def _start(js, monkeypatch, tmp_path, held: dict[str, str | None]):
    """Start and stop the engine once (`main._running`) with stand-ins that note the name the turns of their task would
    carry. The database is the test's own."""
    monkeypatch.setattr(program, "PROGRAM", "all")
    monkeypatch.setattr(settings, "owner", OWNER)
    monkeypatch.setattr(settings, "run_schedule", True)
    monkeypatch.setattr(settings, "database_url", db.engine().url.render_as_string(hide_password=False))
    monkeypatch.setattr(db, "configure", lambda url=None: db.engine())
    monkeypatch.setattr(main, "_stamp_folder", lambda: tmp_path / "logs")

    async def nothing(*_a, **_k):
        return None

    async def code_workers(owner):
        return []

    async def schedule_loop():
        held["schedule"] = db._holder.get()
        await asyncio.sleep(3600)

    async def dispatcher(*_a, **_k):
        held["queue"] = db._holder.get()
        await asyncio.sleep(3600)

    monkeypatch.setattr(startup, "run_startup_fixups", nothing)
    monkeypatch.setattr(startup, "build_lookups", nothing)
    monkeypatch.setattr(startup, "configure_logging", lambda: None)
    monkeypatch.setattr(main, "session_managers", lambda role: [])
    monkeypatch.setattr(schedule, "schedule_loop", schedule_loop)
    monkeypatch.setattr(queue_loop, "run", dispatcher)
    monkeypatch.setattr(browser_code, "start", code_workers)
    try:
        async with main._running("engine"):
            for _ in range(20):
                await asyncio.sleep(0)
    finally:
        asks.set_ask_owner(None)


async def test_the_schedule_pass_and_the_work_queue_turns_are_named(js, monkeypatch, tmp_path, night):
    held: dict[str, str | None] = {}
    await _start(js, monkeypatch, tmp_path, held)
    assert held == {"schedule": "schedule pass", "queue": "work queue"}


# --- the stop ledger ----------------------------------------------------------------------------------------------


def test_the_stop_ledger_lists_what_was_in_flight_and_what_went_back(night):
    said = stopping.stop_ledger("engine", {"queue": ["ask", "tick", "ask"], "code": 2, "reads": 1, "tabs": 3},
                                handed_back=2, not_serving=4.26)
    assert said.startswith("stop.ledger") and "program=engine" in said and "cancelled=9" in said
    assert "queue=3" in said and "code=2" in said and "reads=1" in said and "owner_jobs=0" in said and "tabs=3" in said
    assert "queue_topics=ask,ask,tick" in said and "handed_back=2" in said and "not_serving_s=4.3" in said
    assert night.records[-1].levelno == logging.WARNING, "a stop that cancelled work was not a warning"


def test_a_stop_with_nothing_in_flight_is_info(night):
    stopping.stop_ledger("engine", {}, 0)
    assert night.records[-1].levelno == logging.INFO and "cancelled=0" in night.records[-1].getMessage()


def test_the_stop_requests_time_is_what_not_serving_counts_from():
    stopping._reset()
    assert stopping.seconds_not_serving() is None
    stopping._requested_at = 100.0
    assert stopping.seconds_not_serving(now=107.5) == 7.5
    stopping._reset()


async def test_a_stop_writes_its_ledger_and_leaves_the_stamp_the_next_start_reads(js, monkeypatch, tmp_path, night):
    await _start(js, monkeypatch, tmp_path, {})
    said = night.text()
    assert "restart program=engine" in said and "old_pid" not in said  # nothing before it
    assert said.index("stop.ledger program=engine") < said.index("stop program=engine")
    stamp = stopping._read(tmp_path / "logs", "engine")
    assert stamp["clean"] is True and isinstance(stamp["stopped"], float)


# --- the restart line ---------------------------------------------------------------------------------------------


def test_the_restart_line_shows_the_seconds_not_serving_since_a_clean_stop(night, tmp_path):
    stopping.mark_started(tmp_path, "page", now=1000.0)
    stopping.mark_stopped(tmp_path, "page", now=2000.0)
    before = stopping.mark_started(tmp_path, "page", now=2003.0)
    said = stopping.restart_line("page", before, now=2012.5)
    assert "not_serving_s=12.5" in said and "clean=yes" in said and "old_pid=" in said
    assert night.records[-1].levelno == logging.INFO


def test_a_previous_process_that_did_not_end_cleanly_is_a_warning_with_no_seconds(night, tmp_path):
    stopping.mark_started(tmp_path, "page", now=1000.0)
    before = stopping.mark_started(tmp_path, "page", now=2000.0)  # the first one never stopped
    said = stopping.restart_line("page", before, now=2005.0)
    assert "clean=no" in said and "not_serving_s" not in said
    assert night.records[-1].levelno == logging.WARNING


def test_the_restart_line_with_no_data_folder_or_a_bad_stamp_never_raises(night, tmp_path):
    assert stopping.mark_started(None, "page") == {}
    stopping.mark_stopped(None, "page")
    (tmp_path / stopping.STAMP.format(role="page")).write_text("not json", encoding="utf-8")
    assert stopping.mark_started(tmp_path, "page") == {}
    assert "restart" in stopping.restart_line("page", {})


async def test_a_deferred_step_names_its_turns_by_the_step_action():
    """`process.run_deferred` runs a step's action under `turn_for("process step <action>")`, so the round's follow step
    shows by name in the turn.refused and long-hold lines; the name is gone once the step ends."""
    from types import SimpleNamespace

    from app.jobsearch import process

    seen: list[str | None] = []

    async def fn(session, instance, data):
        seen.append(db._holder.get())
        return {}

    class Session:
        async def get(self, model, key):
            return SimpleNamespace(data={})

    class Moving:
        registry = {"jobs.follow_postings": SimpleNamespace(fn=fn)}
        calls = 0

        async def where_is(self, session, instance_id):
            self.calls += 1
            if self.calls > 1:
                return {"status": "done", "waiting_for": []}
            return {"status": process.RUNNING, "waiting_for": [
                {"kind": "deferred", "step": "s", "payload": {"action": "jobs.follow_postings"}}]}

        async def complete(self, session, instance_id, step, result):
            return None

    async def release(session):
        return None

    import unittest.mock as mock
    with mock.patch.object(db, "release", release):
        await process.run_deferred(Session(), Moving(), 1)
    assert seen == ["process step jobs.follow_postings"] and db._holder.get() is None
