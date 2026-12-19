"""The matcher's numbers kept at each of the owner's decisions and opens (the accuracy plan's 0B; the owner's go,
2026-12-12): a move the owner makes keeps a snapshot on its `StageMove`, Launch opening a role and the role's page
opening each keep one on a `RoleOpen`, and a GET of the role takes no writer's turn. Everything is made up."""

import uuid

from sqlalchemy import select

from app import db
from app.jobsearch import stages
from app.jobsearch.browser import go as apply_go
from app.jobsearch.fit import scoring
from app.jobsearch.models import Opportunity, RoleOpen, StageMove
from app.jobsearch.pipeline import board
from app.jobsearch.pipeline import deck as pipeline
from tests.jobsearch.test_apply_go_tabs import _go
from tests.jobsearch.test_apply_go_tabs import _world as _go_world
from tests.jobsearch.test_go_checks import _packet, _roles, pages  # noqa: F401
from tests.jobsearch.test_go_checks import role as go_role
from tests.jobsearch.test_queue_score import GRADED_SCORING, PROFILE, _role
from tests.support import OWNER, fake_open_links, load_profile

KEYS = {"queue_number", "source", "card_number", "first_hours_bonus", "fit_percent", "haiku_rank", "d", "q", "p",
        "duties", "quals", "preferred", "asks_share", "math", "analysis_made_under"}


async def _world(classes: str = "PPU") -> uuid.UUID:
    async with db.session_factory()() as session:
        await load_profile(session, OWNER, scoring=GRADED_SCORING, settings=PROFILE["settings"])
        role = _role("snap", classes, "met")
        role.analysis_made_under = {"resume": 3, "criteria": 2, "gates": 1, "scoring": 4, "instructions": 7}
        session.add(role)
        await session.commit()
        return role.id


async def _moves(role_id) -> list[StageMove]:
    async with db.session_factory()() as session:
        return list((await session.scalars(select(StageMove).where(
            StageMove.role_id == role_id, StageMove.from_status.is_not(None)).order_by(StageMove.at))).all())


async def _stored_number(role_id) -> int | None:
    async with db.session_factory()() as session:
        profile = await __import__("app.jobsearch.profile.store", fromlist=["current"]).current(session, OWNER)
        role = await session.get(Opportunity, role_id)
        return scoring.queue_percent(role, scoring.bounds(profile))


async def test_an_owner_move_keeps_what_the_matcher_said_of_the_role(js):
    role_id = await _world()
    number = await _stored_number(role_id)
    async with db.session_factory()() as session:
        await board.move(session, OWNER, role_id, stages.APPLIED)
        await session.commit()
    [move] = await _moves(role_id)
    snap = move.snapshot
    assert snap is not None and KEYS <= set(snap), "the snapshot is on the move"
    assert snap["queue_number"] == number, "the number the order sorted the role by, from the same function"
    assert snap["source"] == pipeline.FIT and snap["math"] == scoring.MATH
    assert (snap["duties"], snap["quals"]) == (0, 3) and snap["q"] == round(2 / 3, 4), "the share and its item counts"
    assert snap["asks_share"] is not None and snap["haiku_rank"] is None
    assert snap["analysis_made_under"]["scoring"] == 4, "the analysis's made-under stamp"
    assert snap["status"] == stages.SECOND_IMPRESSION, "as the role stood before the move"


async def test_a_move_no_owner_made_keeps_no_snapshot(js):
    role_id = await _world()
    async with db.session_factory()() as session:
        (await session.get(Opportunity, role_id)).status = stages.FIRST_IMPRESSION
        await session.commit()
    [move] = await _moves(role_id)
    assert move.snapshot is None


async def test_launch_opening_a_role_keeps_a_snapshot_of_it(js, monkeypatch):
    monkeypatch.setattr(apply_go, "go_launch", fake_open_links([], [], []))
    await _go_world(go_role("a", fit=9))
    await _packet("a", "ready")
    await _go()
    roles = await _roles()
    assert roles["a"].go_opened_at is not None
    async with db.session_factory()() as session:
        [row] = (await session.scalars(select(RoleOpen).where(RoleOpen.role_id == roles["a"].id))).all()
    assert row.how == "launch" and row.snapshot is not None and KEYS <= set(row.snapshot)


async def test_the_role_page_opening_posts_a_snapshot_and_the_get_takes_no_writers_turn(client):
    role_id = await _world()
    asked: list[float] = []
    db.turn_watchers.append(asked.append)
    try:
        got = await client.get(f"/api/v1/roles/{role_id}")
    finally:
        db.turn_watchers.remove(asked.append)
    assert got.status_code == 200
    assert asked == [], "a GET of the role takes no write turn"
    async with db.session_factory()() as session:
        assert (await session.scalars(select(RoleOpen))).all() == [], "and keeps no open: only the POST does"
    posted = await client.post(f"/api/v1/roles/{role_id}/open")
    assert posted.status_code == 200 and posted.json() == {"kept": True}
    async with db.session_factory()() as session:
        [row] = (await session.scalars(select(RoleOpen).where(RoleOpen.role_id == role_id))).all()
    assert row.how == "page" and row.snapshot is not None and KEYS <= set(row.snapshot)
    assert (await client.post(f"/api/v1/roles/{uuid.uuid4()}/open")).status_code == 404


async def test_the_page_open_reads_the_role_and_the_numbers_before_it_takes_the_writers_turn(client, monkeypatch):
    """The matcher's numbers are read on a reader; the turn is taken only to add the row and commit."""
    from app.jobsearch.pipeline import snapshot

    role_id = await _world()
    seen: list[str] = []
    real = snapshot.safely

    async def safely(session, owner, role):
        seen.append("numbers read")
        return await real(session, owner, role)

    monkeypatch.setattr(snapshot, "safely", safely)
    watch = lambda _waited: seen.append("turn taken")  # noqa: E731
    db.turn_watchers.append(watch)
    try:
        assert await snapshot.record_page_open(OWNER, role_id) is True
    finally:
        db.turn_watchers.remove(watch)
    assert seen[0] == "numbers read", f"the read came after the turn: {seen}"
    assert "turn taken" in seen
    async with db.session_factory()() as session:
        [row] = (await session.scalars(select(RoleOpen).where(RoleOpen.role_id == role_id))).all()
    assert row.how == "page" and row.snapshot is not None
