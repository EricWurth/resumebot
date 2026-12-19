"""The callers that only look at the scout's connection ask for no writer's turn (`roster.connection_by_slug(...,
writing=False)`): a look on a session nothing has written through is made on a reader. Made-up owner."""

from datetime import UTC, datetime

from app import db
from app.agents import roster
from app.jobsearch.work import availability, job_queue
from tests.split.test_page_reads_take_no_write_lock import turns_recorded
from tests.support import OWNER

NOW = datetime(2026, 7, 1, 13, 0, tzinfo=UTC)


async def _roster(js) -> None:
    async with db.session_factory()() as session:
        await roster.ensure_roster(session, OWNER)
        await session.commit()


async def test_queued_takes_no_turn(js):
    await _roster(js)
    async with db.session_factory()() as session:
        with turns_recorded() as turns:
            await job_queue.queued(session, OWNER, NOW)
    assert not turns.waits and not turns.ends


async def test_untaken_takes_no_turn(js):
    await _roster(js)
    async with db.session_factory()() as session:
        with turns_recorded() as turns:
            await job_queue.untaken(session, OWNER, NOW.replace(hour=1), NOW)
    assert not turns.waits and not turns.ends


async def test_counts_from_takes_no_turn(js):
    await _roster(js)
    async with db.session_factory()() as session:
        with turns_recorded() as turns:
            await availability.counts_from(session, OWNER, now=NOW)
    assert not turns.waits and not turns.ends


async def test_standing_takes_no_turn(js):
    await _roster(js)
    async with db.session_factory()() as session:
        with turns_recorded() as turns:
            await availability.standing(session, OWNER, availability.Question.POOL, now=NOW)
    assert not turns.waits and not turns.ends
