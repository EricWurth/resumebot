"""The engine answers before it works out again what the last run stored. The lookups are the index of the owner's
roles (`same_role.known_roles`) and the classifier (`classifier.train`): each is read on a reader, takes no writer
turn, and is kept for the first pass that asks for it. They and the two steps that work every role out again (the
stored order, the browser's queue) are made in a task of their own once the engine serves
(`startup.finish_after_serving`), so a busy PC does not keep the page waiting minutes (2026-11-24: 84 to 123 s and 73
to 78 s). Everything here is made up."""

import asyncio
import logging

from sqlalchemy import text

from app import db, program
from app.jobsearch import main
from app.jobsearch.browser import code as browser_code
from app.jobsearch.fit import classifier
from app.jobsearch.loops import schedule, startup
from app.jobsearch.pipeline import live_sink
from app.jobsearch.postings import same_role
from app.jobsearch.work.queue import loop as queue_loop
from app.settings import settings
from app.sites import asks
from tests.support import OWNER, let_go, load_profile


async def test_the_lookups_are_built_on_readers_and_take_no_writer_turn(js):
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        await session.commit()
    same_role.clear_cache()
    classifier.clear_cache()
    asked: list[float] = []
    db.turn_watchers.append(asked.append)
    try:
        await startup.build_lookups(OWNER)
    finally:
        db.turn_watchers.remove(asked.append)
    assert asked == [], "a lookup asked for the writer's turn"
    assert OWNER in same_role._KNOWN, "the roles index was not kept"
    assert OWNER in classifier._CACHE, "the classifier's answer was not kept"


async def test_a_lookup_that_fails_is_logged_and_the_next_one_still_runs(js, monkeypatch, caplog):
    reached: list[str] = []

    async def broken(session, owner):
        raise RuntimeError("no index today")

    async def trained(session, owner):
        reached.append(owner)

    monkeypatch.setattr(same_role, "known_roles", broken)
    monkeypatch.setattr(classifier, "train", trained)
    with caplog.at_level(logging.ERROR):
        await startup.build_lookups(OWNER)
    assert reached == [OWNER], "the classifier was not built after the roles index failed"
    assert "start-up lookup the roles index failed" in caplog.text


#: What starts work. Every one of them is recorded by the stand-ins below.
WORK = ["doors", "schedule", "dispatcher", "code workers"]


def _loop(order: list[str], name: str):
    """A stand-in for a function that makes a background task: it notes `name` when the task is made and gives a
    coroutine that only waits (the start cancels it when it ends)."""

    def make(*_args):
        order.append(name)
        return asyncio.sleep(3600)

    return make


async def _start(monkeypatch, order: list[str], role: str = "engine", on_fixups=None) -> None:
    """Start and stop the program `role` once (`main._running`), with the steps replaced by recorders that write their
    name in `order` when they run. The database is the test's own."""
    monkeypatch.setattr(program, "PROGRAM", "all")
    monkeypatch.setattr(settings, "owner", OWNER)
    monkeypatch.setattr(settings, "run_schedule", True)
    monkeypatch.setattr(settings, "database_url", db.engine().url.render_as_string(hide_password=False))
    monkeypatch.setattr(db, "configure", lambda url=None: db.engine())

    async def fixups(session, owner, **kept):
        if on_fixups is not None:
            await on_fixups(session)
        order.append(f"fixups late={kept.get('late')}" if kept.get("late") is not None else "fixups")
        if kept.get("late"):
            order.append(f"late step {kept.get('only')}")

    async def lookups(owner):
        order.append("lookups start")
        await asyncio.sleep(0)
        order.append("lookups end")

    async def code_workers(owner):
        order.append("code workers")
        return []

    monkeypatch.setattr(startup, "run_startup_fixups", fixups)
    monkeypatch.setattr(startup, "build_lookups", lookups)
    monkeypatch.setattr(main, "session_managers", lambda role: order.append("doors") or [])
    monkeypatch.setattr(schedule, "schedule_loop", _loop(order, "schedule"))
    monkeypatch.setattr(queue_loop, "run", _loop(order, "dispatcher"))
    monkeypatch.setattr(browser_code, "start", code_workers)
    try:
        async with main._running(role):
            for _ in range(20):  # let the tasks the start made take their steps
                await asyncio.sleep(0)
    finally:
        asks.set_ask_owner(None)  # the start wired the site loop's asks to the Inbox; the next test gets the default


async def test_the_start_runs_only_the_early_steps_before_the_engine_serves(js, monkeypatch):
    order: list[str] = []
    await _start(monkeypatch, order)
    assert order[0] == "fixups late=False", f"the early steps were not the first thing: {order}"
    assert "fixups" not in order, f"a start ran every step before serving: {order}"


async def test_the_lookups_and_the_late_steps_are_made_after_the_engine_serves_not_before_its_work(js, monkeypatch):
    order: list[str] = []
    await _start(monkeypatch, order)
    assert set(WORK) <= set(order), f"a start the test expects did not happen: {order}"
    first_work = min(order.index(name) for name in WORK)
    late = [i for i, name in enumerate(order) if name.startswith(("lookups", "late step"))]
    assert late, f"the late steps never ran: {order}"
    assert min(late) > first_work, f"a lookup or a late step ran before the engine's work started: {order}"
    steps = [name for name in order if name.startswith(("late step", "lookups start"))]
    assert steps == ["late step ('the browser work queue',)", "lookups start", "late step ('the stored order',)"], steps


async def test_the_whole_app_in_one_process_also_leaves_them_until_it_serves(js, monkeypatch):
    order: list[str] = []
    await _start(monkeypatch, order, role="all")
    first_work = min(order.index(name) for name in WORK)
    assert min(i for i, name in enumerate(order) if name.startswith("lookups")) > first_work, order


async def test_a_late_step_that_is_still_running_is_cancelled_when_the_engine_stops(js, monkeypatch):
    order: list[str] = []
    started = asyncio.Event()

    async def slow(owner):
        started.set()
        await asyncio.sleep(3600)

    await _start(monkeypatch, order)  # the plain start first, so the stand-ins exist
    monkeypatch.setattr(startup, "finish_after_serving", slow)
    task = None
    try:
        async with main._running("engine"):
            await asyncio.wait_for(started.wait(), 30)
            task = next(t for t in asyncio.all_tasks() if t.get_coro().__qualname__.endswith("slow"))
    finally:
        asks.set_ask_owner(None)
    assert task is not None and task.cancelled(), "the late task was left running after the engine stopped"


async def test_the_engine_tells_the_page_to_re_read_once_it_is_ready(js, monkeypatch):
    order: list[str] = []
    told: list[str] = []

    def tell_resync(owner):
        order.append("resync")
        told.append(owner)

    monkeypatch.setattr(live_sink, "tell_resync", tell_resync)
    await _start(monkeypatch, order)
    assert told == [OWNER]
    assert order.index("resync") > max(order.index(name) for name in WORK), "the page was told before the work started"


async def test_the_whole_app_in_one_process_tells_no_page(js, monkeypatch):
    told: list[str] = []
    monkeypatch.setattr(live_sink, "tell_resync", told.append)
    await _start(monkeypatch, [], role="all")
    assert told == []


async def test_the_engines_start_migrates_a_database_left_behind_before_its_first_start_up_step(tmp_path, monkeypatch):
    """R-ARC-03: the engine holds the migrations; the first start-up step must find the tables made and the schema
    stamped at the migration head, even when the file it starts on is empty."""
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    config = Config(str(db.BACKEND_DIR / "alembic.ini"))
    config.set_main_option("script_location", str(db.BACKEND_DIR / "migrations"))
    head = ScriptDirectory.from_config(config).get_current_head()
    db.configure(db.sqlite_url(tmp_path / "empty.db"))
    seen: dict[str, object] = {}

    async def look(session):
        if seen:
            return
        seen["stamped"] = (await session.execute(text("SELECT version_num FROM alembic_version"))).scalars().all()
        seen["tables"] = set((await session.execute(text("SELECT name FROM sqlite_master WHERE type = 'table'")))
                             .scalars())

    try:
        await _start(monkeypatch, [], on_fixups=look)
    finally:
        await let_go()
    assert seen, "no start-up step ran"
    assert seen["stamped"] == [head], "the first start-up step ran before the schema was stamped at the head"
    assert db.OWNED_TABLES <= seen["tables"], "the first start-up step ran before the tables were made"
