"""jobs.profile answers on a reader: with no task it takes no writer turn, and a handed-out task takes one short turn
for its kept copy, after the reply is built. Everything here is made up."""

from types import SimpleNamespace

from sqlalchemy import func, select

from app import db
from app.jobsearch.doors import scout as mcp_server
from app.jobsearch.missions import search_run as run
from app.models.handout import TaskHandout
from tests.split.test_page_reads_take_no_write_lock import turns_recorded
from tests.support import TOKEN, load_profile

OWNER = "owner"


def _ctx():
    return SimpleNamespace(headers={"authorization": f"Bearer {TOKEN}"})


async def _profile(start: bool = False):
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        if start:
            await run.start_round(session, OWNER, focus="banks")
        await session.commit()


async def _handouts() -> int:
    async with db.read_session_factory()() as session:
        return await session.scalar(select(func.count()).select_from(TaskHandout))


async def _warm():
    """The check-in row exists, as every call's `before` makes it, so the call under test starts from there."""
    await mcp_server.jobs_profile(_ctx())


async def test_with_no_search_open_the_call_takes_no_writer_turn(js, door):
    await _profile()
    await _warm()
    with turns_recorded() as turns:
        reply = await mcp_server.jobs_profile(door)
    assert reply["task"] is None and "Stop here" in reply["note"]
    # `before` (the check-in note) is its own turn; the tool itself takes none.
    assert len(turns.waits) == 1, f"the tool took a writer turn: {turns.waits}"


async def test_a_handed_out_task_takes_one_turn_for_its_copy_and_the_copy_is_kept_once(js, door):
    await _profile()
    await _warm()
    async with db.session_factory()() as session:
        await run.start_round(session, OWNER, focus="banks")
        await session.commit()
    base = await _handouts()
    with turns_recorded() as turns:
        reply = await mcp_server.jobs_profile(door)
    assert reply["task"] is not None
    assert len(turns.waits) == 2, f"more than the check-in and the hand-out's turn: {turns.waits}"
    assert await _handouts() == base + 1, "the hand-out's copy is kept"
    await mcp_server.jobs_profile(door)
    assert await _handouts() == base + 1, "an identical payload is not kept twice"


async def test_a_profile_not_yet_set_still_answers_the_same_refusal(js, door):
    reply = await mcp_server.jobs_profile(door)
    assert reply["ok"] is False and "hasn't said what to look for" in reply["reason"]
