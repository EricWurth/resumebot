"""A runner's heartbeat and the check-in note are best effort: a busy write turn is never an answer of 503 for them
(found on the night of 2026-11-25: 161 heartbeat 503s and 71 check-in rows skipped while another call held the turn).
Synthetic data only."""

from httpx import ASGITransport, AsyncClient

from app import db
from app.errors import Busy
from app.jobsearch.main import app
from app.jobsearch.work import session_lifecycle


async def post(body: dict):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        return await client.post("/api/v1/agent/heartbeat", json=body)


async def test_a_session_alive_word_that_finds_the_turn_busy_is_answered_ok_and_not_stopped(js, monkeypatch):
    monkeypatch.setattr("app.jobsearch.routes.runner.token_ok", lambda header: True)

    async def busy(*_a, **_k):
        raise Busy()

    monkeypatch.setattr(session_lifecycle, "settle", busy)
    reply = await post({"session_id": "scout-abc", "state": "alive"})
    assert reply.status_code == 200
    assert reply.json() == {"ok": True, "stop": False}


async def test_the_runners_idle_word_that_finds_the_turn_busy_is_answered_ok(js, monkeypatch):
    monkeypatch.setattr("app.jobsearch.routes.runner.token_ok", lambda header: True)

    async def busy(*_a, **_k):
        raise Busy()

    monkeypatch.setattr(session_lifecycle, "settle", busy)
    reply = await post({"session_id": "runner-idle", "state": "idle"})
    assert reply.status_code == 200


async def test_the_boot_word_that_finds_the_turn_busy_is_still_refused_so_the_runner_asks_again(js, monkeypatch):
    """The runner sends its start again on any answer but 200 (`announceStart`): a lost start is not best effort."""
    monkeypatch.setattr("app.jobsearch.routes.runner.token_ok", lambda header: True)

    async def busy(*_a, **_k):
        raise Busy()

    monkeypatch.setattr(session_lifecycle, "settle", busy)
    reply = await post({"session_id": "runner-start", "state": "boot", "runner": "r"})
    assert reply.status_code == 503


def a_door(before):
    import logging
    from pathlib import Path

    from app.jobsearch.work.door import Door

    return Door("t", "t", log=logging.getLogger("t"), label="t", token_ok=lambda header: True,
                token_file=lambda: Path("none"), no_token=("no", "no"), if_it_fails="again", before=before)


CTX = type("Ctx", (), {"headers": {}})()


async def test_a_check_in_note_that_finds_the_turn_busy_is_skipped_and_the_call_goes_on(js):
    async def note(session, owner):
        raise Busy()

    door = a_door(note)

    async def body(session, owner):
        return {"ok": True}

    assert await door.call(CTX, "jobs.x", body) == {"ok": True}


async def test_a_check_in_note_waits_only_a_moment_for_the_turn(js):
    """The note is bookkeeping: it must not keep the call it rides on waiting the full wait of a tool call (5 s) for a
    turn another call holds."""
    from app import db

    seen: list[float] = []

    async def note(session, owner):
        seen.append(db._limits()[0])

    async def body(session, owner):
        seen.append(db._limits()[0])
        return {"ok": True}

    await a_door(note).call(CTX, "jobs.x", body)
    assert seen[0] < 2 <= seen[1], seen


async def test_the_ended_word_that_finds_the_turn_busy_is_refused_so_the_runner_sends_it_again(js, monkeypatch):
    """An `ended` word carries the session's cost, the claim releases and the usage limit; none is made up later,
    so a Busy one is answered 503 and the runner resends it (found in the 2026-12-01 code review, pool-spend-02, -06).
    The alive and idle words stay best effort (above)."""
    monkeypatch.setattr("app.jobsearch.routes.runner.token_ok", lambda header: True)

    async def busy(*_a, **_k):
        raise Busy()

    monkeypatch.setattr(session_lifecycle, "settle", busy)
    reply = await post({"session_id": "analyst-abc", "state": "ended"})
    assert reply.status_code == 503


async def test_the_usage_limit_of_an_ended_word_is_held_though_the_turn_was_busy(js, monkeypatch):
    """The limit needs no write: the runner's word holds it in the app's memory before any database call, so the pool
    does not start sessions into it while the word waits to be resent (pool-spend-06)."""
    from datetime import UTC, datetime, timedelta

    from app.jobsearch.work import availability
    from app.settings import settings

    monkeypatch.setattr("app.jobsearch.routes.runner.token_ok", lambda header: True)
    availability.forget()

    async def busy(*_a, **_k):
        raise Busy()

    monkeypatch.setattr(session_lifecycle, "settle", busy)
    resets = datetime.now(UTC) + timedelta(hours=2)
    reply = await post({"session_id": "analyst-abc", "state": "ended", "usage_limit": "limit reached",
                        "limit": {"resets_at": resets.isoformat(), "text": "limit reached"}})
    assert reply.status_code == 503
    held = availability._limit_memory.get(settings.owner)
    assert held is not None and abs((held - resets).total_seconds()) < 1
    availability.forget()


async def test_an_ended_word_whose_release_finds_the_turn_busy_is_raised_so_it_is_sent_again(js, monkeypatch):
    """`session_kinds.heard` logs any other failure of a kind's part, but a Busy for an ended word must reach the
    heartbeat route (503) or the claims and seat of the ended session are never released."""
    import pytest

    from app.jobsearch.work import session_kinds

    async def busy(*_a, **_k):
        raise Busy()

    class Adapter:
        heard = staticmethod(busy)

    class Wire:
        adapters = {"any": Adapter}

    class Row:
        name = "any"

    monkeypatch.setattr(session_kinds, "of_runner", lambda word: Row)
    monkeypatch.setattr(session_kinds, "_wire", lambda: Wire)
    async with db.session_factory()() as session:
        with pytest.raises(Busy):
            await session_kinds.heard(session, "o", "any", "scout-abc", "ended")
        assert await session_kinds.heard(session, "o", "any", "scout-abc", "alive") is None
