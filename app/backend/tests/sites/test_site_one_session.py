"""A site project is worked by one session at a time (docs/PRD.md 47.2, 47.4). Once a session has taken the claim made
for a project, no other runner is handed it while that session lives; it is free again when the session ends or falls
silent for the hold. Synthetic data only."""

import uuid
from datetime import UTC, datetime, timedelta

from app import db
from app.agents import roster
from app.jobsearch.work import hand_outs, session_kinds
from app.sites import projects, where
from app.sites import tools as site_tools
from app.sites.models import PlanItemAction, PlanTask, PlanTaskMode, PlanTaskStatus
from tests.support import OWNER

NOW = datetime.now(UTC)


async def _project_with_todo_items() -> uuid.UUID:
    async with db.session_factory()() as session:
        await roster.ensure_roster(session, OWNER)
        site = await where.add(session, OWNER, "https://one.example.test/jobs", "job_board")
        project = await projects.create_project(
            session, OWNER, site.id, "Read it", "Its listings can be read", created_by="you")
        for position in (1, 2):
            session.add(PlanTask(
                owner=OWNER, project_id=project.id, plan_id=None, plan_version=1, position=position,
                item_key=f"do-{position}", title=f"Item {position}", group_label="Do", action=PlanItemAction.do,
                mode=PlanTaskMode.plan, status=PlanTaskStatus.todo, context={}, data={}))
        await session.commit()
        return project.id


async def _claim_and_take(project: uuid.UUID, runner: str, sid: str, at: datetime = NOW) -> None:
    async with db.session_factory()() as session:
        row = await hand_outs.claim(session, OWNER, hand_outs.SITE, [project], runner, at)
        assert row is not None
        assert await hand_outs.take(session, OWNER, hand_outs.SITE, row.id, sid, at) == [str(project)]
        await session.commit()


async def _free(now: datetime = NOW, mine=()) -> list[uuid.UUID]:
    async with db.session_factory()() as session:
        return await site_tools.free(session, OWNER, now, mine=mine)


async def _hear(sid: str, state: str, now: datetime = NOW) -> None:
    async with db.session_factory()() as session:
        await session_kinds.heard(session, OWNER, "site", sid, state)
        await session.commit()


async def test_a_project_one_session_has_taken_is_not_handed_to_another_runner(js):
    project = await _project_with_todo_items()
    assert await _free() == [project]
    await _claim_and_take(project, "runner-a", "sid-a")
    assert await _free() == [], "another runner is not offered the project a live session is working"
    async with db.session_factory()() as session:
        asked = await session_kinds.hand_out(session, OWNER, "runner-b", now=NOW)
    assert asked["next"] != "site", "the hand-out claims nothing of the kind for the next idle runner"
    async with db.session_factory()() as session:
        assert await site_tools.waiting_projects(session, OWNER, frozenset({project}))
        taken = await site_tools.work_next(session, OWNER, None, "sid-a")
    assert [p["project_id"] for p in taken["projects"]] == [str(project)], "its own session still sees it"


async def test_the_project_is_free_again_when_its_session_is_heard_ended(js):
    project = await _project_with_todo_items()
    start = datetime.now(UTC)  # one real clock: the heartbeat runs at it too, so only 'ended' can free the project
    await _claim_and_take(project, "runner-a", "sid-a", start)
    await _hear("sid-a", "alive")
    assert await _free(start) == []
    await _hear("sid-a", "ended")
    later = datetime.now(UTC) + timedelta(seconds=1)
    assert await _free(later) == [project], "the follow-up session a wake asks for is not kept waiting"


async def test_a_taken_claim_never_heard_from_stops_holding_after_the_bound(js):
    project = await _project_with_todo_items()
    await _claim_and_take(project, "runner-a", "sid-a")
    assert await _free(NOW + hand_outs.TAKEN_HOLD - timedelta(seconds=5)) == []
    assert await _free(NOW + hand_outs.TAKEN_HOLD + timedelta(seconds=5)) == [project]


async def test_an_alive_word_keeps_the_hold_for_another_bound(js):
    project = await _project_with_todo_items()
    await _claim_and_take(project, "runner-a", "sid-a")
    async with db.session_factory()() as session:
        await hand_outs.renew_taken(session, OWNER, hand_outs.SITE, "sid-a", NOW + timedelta(minutes=4))
        await session.commit()
    assert await _free(NOW + timedelta(minutes=8)) == []
    assert await _free(NOW + timedelta(minutes=10)) == [project]


async def test_an_alive_word_after_a_long_silence_takes_the_project_back(js):
    project = await _project_with_todo_items()
    start = datetime.now(UTC) - timedelta(minutes=20)  # the engine was down, or the PC asleep: the hold lapsed
    await _claim_and_take(project, "runner-a", "sid-a", start)
    assert await _free() == [project], "the hold has lapsed"
    await _hear("sid-a", "alive")
    assert await _free() == [], "the live session has its project again"


async def test_an_alive_word_does_not_take_back_a_project_another_session_now_holds(js):
    project = await _project_with_todo_items()
    start = datetime.now(UTC) - timedelta(minutes=20)
    await _claim_and_take(project, "runner-a", "sid-a", start)
    await _claim_and_take(project, "runner-b", "sid-b", datetime.now(UTC))
    await _hear("sid-a", "alive")
    async with db.session_factory()() as session:
        mine = await hand_outs.held_taken(session, OWNER, hand_outs.SITE, datetime.now(UTC), except_session="sid-b")
    assert mine == set(), "the lapsed claim stays lapsed while another live session holds the project"


async def test_a_late_alive_word_does_not_revive_the_hold_of_a_session_that_ended(js):
    project = await _project_with_todo_items()
    await _claim_and_take(project, "runner-a", "sid-a")
    async with db.session_factory()() as session:
        assert await hand_outs.end_taken(session, OWNER, hand_outs.SITE, "sid-a", NOW + timedelta(minutes=1))
        await session.commit()
    async with db.session_factory()() as session:  # a word resent after the end, from the same session
        await hand_outs.renew_taken(session, OWNER, hand_outs.SITE, "sid-a", NOW + timedelta(minutes=2))
        await session.commit()
    async with db.session_factory()() as session:
        held = await hand_outs.held_taken(session, OWNER, hand_outs.SITE, NOW + timedelta(minutes=3))
    assert held == set(), "the project the session let go stays free"
    assert await _free(NOW + timedelta(minutes=3)) == [project]


async def test_a_second_end_for_one_session_frees_nothing_and_is_no_missed_post(js):
    project = await _project_with_todo_items()
    await _claim_and_take(project, "runner-a", "sid-a")
    async with db.session_factory()() as session:
        assert await hand_outs.end_taken(session, OWNER, hand_outs.SITE, "sid-a", NOW + timedelta(minutes=1))
        await session.commit()
    async with db.session_factory()() as session:  # the end heard again: nothing is held, and the write is answered
        assert not await hand_outs.end_taken(session, OWNER, hand_outs.SITE, "sid-a", NOW + timedelta(minutes=2))
        await session.commit()
