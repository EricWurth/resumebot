"""What the night left undone and the night's spend line are rows (`js_engine_facts`), written when the day's last
ticked block ends, so the page shows them without the engine's memory (the split of the app into a page and an engine,
the owner's point 3). Everything here is made up."""

import json
from datetime import UTC, datetime, timedelta

from app import db
from app.jobsearch import facts
from app.jobsearch.pool import core as pool
from app.jobsearch.profile.schema import NETWORK_MISSIONS, grid_of
from tests.builders import analysis_setup
from tests.support import OWNER, pin_clock, save_settings

ZONE = "America/New_York"


def _at(hour: int, minute: int = 0, day: int = 15) -> datetime:
    """An instant that is this local time in `ZONE` on a June day of 2027 (UTC-4)."""
    return datetime(2027, 6, day, hour, minute, tzinfo=UTC) + timedelta(hours=4)


async def _window_ends() -> None:
    """The schedule's two looks around 7 AM, as its loop makes them: the second finds the day's last block ended (the
    grids of the missions that read the network tick 1 to 7 AM), and the loop commits what it wrote."""
    await save_settings(OWNER, run_hours={m: grid_of(range(1, 7)) for m in NETWORK_MISSIONS})
    async with db.session_factory()() as session:
        assert not await pool.note_window(session, OWNER, _at(6, 55))
        assert await pool.note_window(session, OWNER, _at(7, 0)), "taken as the day's last block ends"
        await session.commit()


async def test_when_the_window_ends_both_lines_are_written_as_facts_another_session_reads(js, monkeypatch):
    pin_clock(monkeypatch, _at(7, 0), ZONE)
    await analysis_setup()
    await _window_ends()
    async with db.read_session_factory()() as other:
        left = json.loads(await facts.get(other, OWNER, "night_left"))
        spend = json.loads(await facts.get(other, OWNER, "night_spend"))
    assert left["day"] == spend["day"] == "2027-06-15"
    assert set(left["left"]) == set(pool.KINDS)
    assert left["left"][pool.RESEARCHER].startswith("At 7:00 AM: 3 left"), left["left"]
    assert spend["line"].startswith("Spent $") and "researcher 3 left" in spend["line"], spend["line"]


async def test_an_engine_restart_inside_the_last_block_still_writes_the_lines_when_it_ends(js, monkeypatch):
    """The last look is process memory; a restart inside the last block lost it and the day's lines were never written
    (found in the 2026-12-01 review, pool-spend-05)."""
    pin_clock(monkeypatch, _at(7, 0), ZONE)
    await analysis_setup()
    await save_settings(OWNER, run_hours={m: grid_of(range(1, 7)) for m in NETWORK_MISSIONS})
    async with db.session_factory()() as session:
        assert not await pool.note_window(session, OWNER, _at(3, 30))
        pool._in_window.clear()  # the engine restarted
        assert not await pool.note_window(session, OWNER, _at(6, 55))
        pool._in_window.clear()  # and again
        assert await pool.note_window(session, OWNER, _at(7, 0)), "taken though the look before it was forgotten"
        await session.commit()
    async with db.session_factory()() as session:
        assert json.loads(await facts.get(session, OWNER, "night_spend"))["day"] == "2027-06-15"
        pool._in_window.clear()
        assert not await pool.note_window(session, OWNER, _at(7, 5)), "once for the day, restart or not"


async def test_a_look_that_finds_the_window_has_not_ended_takes_no_writers_turn(js, monkeypatch):
    pin_clock(monkeypatch, _at(6, 50), ZONE)
    asked: list[float] = []
    watch = asked.append
    db.turn_watchers.append(watch)
    try:
        async with db.session_factory()() as session:
            assert not await pool.note_window(session, OWNER, _at(6, 50))
            assert not await pool.note_window(session, OWNER, _at(6, 55))
    finally:
        db.turn_watchers.remove(watch)
    assert asked == [], "the look read on a reader: no writer's turn was asked for"


async def test_the_page_shows_both_lines_from_the_rows_with_nothing_kept_in_memory(js, client, monkeypatch):
    assert not hasattr(pool, "_night_left") and not hasattr(pool, "_night_spend"), "the lines live in rows only"
    pin_clock(monkeypatch, _at(7, 0), ZONE)
    await analysis_setup()
    await _window_ends()
    pin_clock(monkeypatch, _at(9, 30), ZONE)
    sessions = (await client.get("/api/v1/agent-kinds/sessions")).json()
    assert sessions["budget_line"].startswith("Spent $") and "researcher 3 left" in sessions["budget_line"], sessions
    health = {k["kind"]: k["health"] for k in (await client.get("/api/v1/agent-kinds")).json()}
    assert health[pool.RESEARCHER].startswith("At 7:00 AM: 3 left"), health


async def test_the_next_day_the_lines_of_the_day_before_are_not_shown(js, client, monkeypatch):
    pin_clock(monkeypatch, _at(7, 0), ZONE)
    await analysis_setup()
    await _window_ends()
    # Old: any later day hid them. New (PRD 25.14): the newest finished day shows until the day after it ends, so a
    # block that ended at midnight and was taken just after it still shows on the new day; two days on it is gone.
    pin_clock(monkeypatch, _at(9, 30, day=17), ZONE)
    assert (await client.get("/api/v1/agent-kinds/sessions")).json()["budget_line"] is None
    health = {k["kind"]: k["health"] for k in (await client.get("/api/v1/agent-kinds")).json()}
    assert not (health[pool.RESEARCHER] or "").startswith("At 7:00 AM"), health


async def _lines_day() -> tuple[str, str]:
    async with db.session_factory()() as session:
        return (json.loads(await facts.get(session, OWNER, "night_left"))["day"],
                json.loads(await facts.get(session, OWNER, "night_spend"))["day"])


async def test_a_day_that_changes_inside_a_block_takes_the_lines_of_the_day_that_ended(js, monkeypatch):
    """A grid of 22 to 24 on every day: the look at 00:03 finds the block over and ticked time on the new day, yet the
    day that ended is due (found in the 2026-12-01 review, missions-r2-1)."""
    pin_clock(monkeypatch, _at(0, 3, day=16), ZONE)
    await analysis_setup()
    await save_settings(OWNER, run_hours={m: grid_of(range(22, 24)) for m in NETWORK_MISSIONS})
    async with db.session_factory()() as session:
        assert not await pool.note_window(session, OWNER, _at(23, 30))
        assert await pool.note_window(session, OWNER, _at(0, 3, day=16)), "the day that ended is taken"
        await session.commit()
    assert await _lines_day() == ("2027-06-15", "2027-06-15")
    async with db.session_factory()() as session:
        left = json.loads(await facts.get(session, OWNER, "night_left"))["left"]
    assert left[pool.RESEARCHER].startswith("At 11:59 PM"), left


async def test_a_restart_on_a_day_with_no_ticked_block_takes_the_day_that_ended(js, monkeypatch):
    """The engine was down across the last block's end and restarts on a day with no ticked block (missions-r3-5)."""
    pin_clock(monkeypatch, _at(10, 0, day=16), ZONE)
    await analysis_setup()
    await save_settings(OWNER, run_hours={m: grid_of(range(1, 7), days=("tue",)) for m in NETWORK_MISSIONS})
    async with db.session_factory()() as session:
        await facts.put(session, OWNER, "night_spend", json.dumps({"day": "2027-06-14", "line": "old"}))
        await session.commit()
    async with db.session_factory()() as session:
        pool._in_window.clear()
        assert await pool.note_window(session, OWNER, _at(10, 0, day=16))
        await session.commit()
    assert await _lines_day() == ("2027-06-15", "2027-06-15")


async def test_a_restart_on_a_day_with_no_ticked_block_takes_nothing_when_the_day_is_taken(js, monkeypatch):
    pin_clock(monkeypatch, _at(10, 0, day=16), ZONE)
    await analysis_setup()
    await save_settings(OWNER, run_hours={m: grid_of(range(1, 7), days=("tue",)) for m in NETWORK_MISSIONS})
    async with db.session_factory()() as session:
        await facts.put(session, OWNER, "night_spend", json.dumps({"day": "2027-06-16", "line": "kept"}))
        await session.commit()
    async with db.session_factory()() as session:
        pool._in_window.clear()
        assert not await pool.note_window(session, OWNER, _at(10, 0, day=16))


async def test_a_restart_inside_a_block_takes_nothing(js, monkeypatch):
    pin_clock(monkeypatch, _at(3, 0, day=15), ZONE)
    await analysis_setup()
    await save_settings(OWNER, run_hours={m: grid_of(range(1, 7)) for m in NETWORK_MISSIONS})
    async with db.session_factory()() as session:
        await facts.put(session, OWNER, "night_spend", json.dumps({"day": "2027-06-14", "line": "old"}))
        await session.commit()
    async with db.session_factory()() as session:
        pool._in_window.clear()
        assert not await pool.note_window(session, OWNER, _at(3, 0, day=15))
