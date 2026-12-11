"""The re-ranking the owner's own profile edit asks for is the owner's start: it runs at any hour, not only in the
ticked hours of the analysis grid (CLAUDE.md, the grids' paragraph; docs/PRD.md 2.57.4). A save by the app or a test
is not."""

from datetime import UTC, datetime

from app import db
from app.jobsearch.actors import BY_OWNER
from app.jobsearch.profile import store as profile_store
from app.jobsearch.profile.schema import grid_of
from app.jobsearch.work import hours as night
from app.jobsearch.work import schedule_gate as gate
from app.jobsearch.work import session_kinds
from tests.support import FIVE, OWNER, load_profile, pin_clock, save_settings, ticked_except

ZONE = "America/New_York"
NOON = datetime(2027, 6, 15, 16, 0, tzinfo=UTC)  # noon in ZONE; no hour is ticked, so the clock is moot
BIGGER = {"asks": [{**FIVE["asks"][0], "points": 4}, *FIVE["asks"][1:]]}


async def _setup(monkeypatch) -> None:
    pin_clock(monkeypatch, NOON, ZONE)
    monkeypatch.setattr(night, "in_ticked", ticked_except("analyse_finds"))  # the grid reads no ticked hour now
    async with db.session_factory()() as session:
        await load_profile(session, OWNER, scoring=FIVE)
        await session.commit()
    await save_settings(OWNER, run_hours={"analyse_finds": grid_of([])})


async def _look() -> tuple[session_kinds._Ctx, set[str] | None]:
    async with db.session_factory()() as session:
        settings = (await profile_store.current(session, OWNER)).settings
        ctx = await session_kinds._ctx(session, OWNER, settings, NOON)
        looked = await session_kinds._look(session, OWNER)
    return ctx, None if looked is None else looked[0]


async def test_the_rank_an_owners_profile_edit_asks_for_is_started_outside_the_analysis_grid(client, monkeypatch):
    await _setup(monkeypatch)
    ctx, closed = await _look()
    assert ctx.started_for(session_kinds.RESEARCHER, gate.STEP_GRIDS["rank"]) is False
    assert closed is not None and f"{gate.STEP_PREFIX}rank" in closed, "the grid holds the rank before the edit"

    saved = await client.put("/api/v1/profile/scoring", json={"data": BIGGER})
    assert saved.json()["saved"] is True
    ctx, closed = await _look()
    assert closed is not None and f"{gate.STEP_PREFIX}rank" not in closed


async def test_a_save_that_is_not_the_owners_starts_nothing(js, monkeypatch):
    await _setup(monkeypatch)
    async with db.session_factory()() as session:
        await profile_store.save(session, OWNER, "scoring", BIGGER, by="test")
        await session.commit()
    ctx, _ = await _look()
    assert ctx.started_for(session_kinds.RESEARCHER, gate.STEP_GRIDS["rank"]) is False
    assert BY_OWNER == "owner"


async def test_a_saved_prioritization_works_the_roles_out_again_with_no_hour_ticked(client, monkeypatch):
    await _setup(monkeypatch)
    await _no_hour_is_ticked()
    saved = await client.put("/api/v1/profile/scoring", json={"data": BIGGER})
    assert saved.json()["saved"] is True and saved.json()["version"] == 2
    ctx, closed = await _look()
    assert closed is not None and f"{gate.STEP_PREFIX}rank" not in closed


async def _no_hour_is_ticked() -> None:
    async with db.session_factory()() as session:
        settings = (await profile_store.current(session, OWNER)).settings
    assert not any(settings.run_hours["analyse_finds"].values())


async def test_the_save_lifts_only_the_rank_not_the_rest_of_the_analysis_grid(client, monkeypatch):
    """The owner's exemption is the re-ranking his edit asks for (CLAUDE.md); the grid's other scheduled work waits."""
    from app.jobsearch.pool import core as pool

    await _setup(monkeypatch)
    saved = await client.put("/api/v1/profile/scoring", json={"data": BIGGER})
    assert saved.json()["saved"] is True
    ctx, closed = await _look()
    assert closed is not None and f"{gate.STEP_PREFIX}rank" not in closed
    assert f"{gate.STEP_PREFIX}research" in closed, "the role reads stay on their grid"
    for rung in ("analysis", "coach", "facts", "tagging", "night_packets"):
        assert ctx.started_for(session_kinds.RESEARCHER, gate.RUNG_GRIDS[rung]) is False, rung
    async with db.session_factory()() as session:
        assert await pool.owner_running(session, OWNER, session_kinds.RESEARCHER, NOON) is False
