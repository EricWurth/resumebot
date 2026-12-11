"""A look at the profile in force or at the scout's connection takes no writer's turn (the owner, 2026-11-10: reading
must not lock everything). The roster's write paths are unchanged: `touch` still stamps
`last_seen_at` and `present` still leaves it. Synthetic data only."""

from datetime import UTC, datetime, timedelta

from app import db
from app.agents import roster
from app.jobsearch.profile import store
from app.models.agent import AgentConnection
from tests.support import OWNER, load_profile


async def _turns(look) -> int:
    asked: list[float] = []
    db.turn_watchers.append(asked.append)
    try:
        await look()
    finally:
        db.turn_watchers.remove(asked.append)
    return len(asked)


async def test_the_profile_in_force_is_looked_at_without_the_writers_turn(js):
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        await session.commit()

    async def look():
        async with db.session_factory()() as session:
            held = await store.in_force(session, OWNER)
            assert any(i is not None for i in held.ids)

    assert await _turns(look) == 0


async def test_the_scouts_connection_is_looked_at_without_the_writers_turn(js):
    async with db.session_factory()() as session:
        await roster.ensure_roster(session, OWNER)
        await session.commit()

    async def look():
        async with db.session_factory()() as session:
            conn = await roster.connection_by_slug(session, OWNER, roster.SCOUT, writing=False)
            assert conn is not None and conn.slug == roster.SCOUT and conn.paused is False

    assert await _turns(look) == 0


async def test_a_look_inside_a_write_still_sees_the_rows_it_wrote(js):
    async with db.session_factory()() as session:
        await roster.ensure_roster(session, OWNER)
        conn = await roster.connection_by_slug(session, OWNER, roster.SCOUT)
        conn.paused = True
        assert (await roster.connection_by_slug(session, OWNER, roster.SCOUT, writing=False)).paused is True


async def test_touch_stamps_last_seen_and_present_leaves_it(js, monkeypatch):
    now = datetime(2026, 12, 1, 3, 0, tzinfo=UTC)

    class Clock(datetime):
        current = datetime(2026, 12, 1, 3, 0, tzinfo=UTC)

        @classmethod
        def now(cls, tz=None):
            return cls.current

    monkeypatch.setattr(roster, "datetime", Clock)
    async with db.session_factory()() as session:
        await roster.touch(session, OWNER, alive=True, kind="search")
        await session.commit()
    Clock.current = now + timedelta(minutes=5)
    async with db.session_factory()() as session:
        await roster.present(session, OWNER)
        await session.commit()
    async with db.session_factory()() as session:
        conn = await roster.connection_by_slug(session, OWNER, roster.SCOUT)
        assert isinstance(conn, AgentConnection)
        assert conn.last_seen_at.replace(tzinfo=UTC) == now
        assert conn.checked_in_at.replace(tzinfo=UTC) == now + timedelta(minutes=5)
        assert conn.session_kind is None
