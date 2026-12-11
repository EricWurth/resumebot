"""The owner's Run now asks are rows (`js_engine_facts`, `facts.py`), not values in one program's memory: the page
writes an ask and the engine's hand-out reads it (the split of the app into a page and an engine, the owner's
point 3). Each case writes in one session and reads in another, a reader's, which sees only what was committed.
Every name here is made up."""

from datetime import UTC, datetime, timedelta

from app import db
from app.jobsearch import facts
from app.jobsearch.missions import core as missions
from app.jobsearch.pool import core as pool
from tests.support import OWNER, committed

NOW = datetime(2026, 11, 4, 12, 0, tzinfo=UTC)
READER = pool.BROWSER_READER


async def _read(call, *args, **kwargs):
    """What `call(reader, ...)` answers in a reader's session of its own: only what is committed."""
    async with db.read_session_factory()() as reader:
        return await call(reader, *args, **kwargs)


async def test_a_run_now_ask_one_session_made_stands_for_an_hour_in_another(js):
    assert not hasattr(pool, "_asked"), "the ask is a row: no program keeps it in memory"
    assert pool.ASK_STANDS == timedelta(hours=1)
    assert await _read(pool.browser_asked, OWNER, NOW) is False
    await committed(pool.ask_browser, OWNER, pool.PATHFINDER, NOW)
    assert await _read(pool.browser_asked, OWNER, NOW + timedelta(minutes=59)) is True
    assert await _read(pool.browser_asked, OWNER, NOW + pool.ASK_STANDS) is False, "an ask stands for an hour"


async def test_an_ask_is_used_up_once_and_using_it_up_again_changes_nothing(js):
    await committed(pool.ask_browser, OWNER, READER, NOW)
    await committed(pool.ask_browser, OWNER, pool.PATHFINDER, NOW)
    await committed(pool.use_up_browser_ask, OWNER, READER)
    assert await _read(facts.get_many, OWNER, "asked:") == {f"asked:{pool.PATHFINDER}": NOW.isoformat()}
    await committed(pool.use_up_browser_ask, OWNER, READER)  # nothing left of it: no error, nothing changed
    assert await _read(pool.browser_asked, OWNER, NOW) is True, "the other kind's ask is its own"


async def test_work_the_owner_started_is_theirs_for_an_hour_whoever_reads(js):
    assert not hasattr(pool, "_owner_asked"), "the owner's hour is a row: no program keeps it in memory"
    await committed(pool.owner_started_mission, OWNER, missions.ANALYSE, NOW)
    assert await _read(pool.owner_started_at, OWNER, pool.RESEARCHER) == NOW
    assert await _read(pool.owner_running, OWNER, pool.RESEARCHER, NOW + timedelta(minutes=59)) is True
    assert await _read(pool.owner_running, OWNER, pool.RESEARCHER, NOW + pool.ASK_STANDS) is False
    assert await _read(pool.owner_running, OWNER, pool.WRITER, NOW) is False, "each kind has its own hour"
    assert await _read(pool.owner_started_at, OWNER, pool.WRITER) is None
    assert await _read(pool.owners_running, OWNER, NOW) == {pool.RESEARCHER}
    assert await _read(pool.owners_running, OWNER, NOW + pool.ASK_STANDS) == set()


async def test_the_claim_uses_up_the_ask_and_not_the_owners_hour(js):
    await committed(pool.ask_browser, OWNER, READER, NOW)
    await committed(pool.use_up_browser_ask, OWNER, READER)
    assert await _read(pool.browser_asked, OWNER, NOW) is False
    assert await _read(pool.owner_running, OWNER, READER, NOW) is True
    assert await _read(pool.owners_running, OWNER, NOW) == {READER}


async def test_the_pool_starts_no_browser_session_on_its_own_while_reading_is_paused(js, monkeypatch):
    from app.jobsearch.fetch import light_check

    monkeypatch.setattr(light_check, "on", True)
    light_check.reset()
    held = lambda kind, at=NOW: _read(pool.automatic_browser_held, OWNER, kind, at)  # noqa: E731
    assert await held(READER) is False, "not paused: the pool starts sessions as before"
    monkeypatch.setattr(light_check, "_paused_at", 1.0)
    assert light_check.paused()
    assert await held(READER) is True, "paused: no automatic session"
    await committed(pool.ask_browser, OWNER, READER, NOW)
    assert await held(READER) is False, "the owner's Run now still starts one"
    assert await held(pool.PATHFINDER) is True, "the ask is of its own kind"
    assert await held(READER, NOW + timedelta(minutes=61)) is True, "an ask stands for an hour only"
    await committed(facts.put, OWNER, pool.OWNER_ASKED + READER, NOW.isoformat())  # Launch, a door run
    assert await held(READER, NOW + timedelta(minutes=30)) is False
    monkeypatch.setattr(light_check, "_paused_at", None)
    assert await held(READER, NOW + timedelta(hours=2)) is False, "the pause ended: the pool starts sessions again"
