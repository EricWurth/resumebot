"""A dry run of the re-gate (the `regate` owner action asked with dry_run) plans over every role and posting, so it must
not hold the writer's turn through the pass, and it reads the roles a page at a time and gives the event loop back as
the real run does (2026-12-14: it read every role in one savepoint of the writer's session and stalled the engine until
it was restarted). Made-up data."""

import asyncio

from sqlalchemy import select

from app import db
from app.jobsearch import stages
from app.jobsearch.gating import regate
from app.jobsearch.models import Opportunity
from app.jobsearch.postings import coop
from app.jobsearch.profile import store as profile_store
from tests.jobsearch.test_regate import TODAY, _a_log_to_tighten, _stopped_in_the_log, gates
from tests.support import OWNER


async def _tightened(postings: int, roles: int) -> None:
    await _a_log_to_tighten(postings, roles)
    async with db.session_factory()() as session:
        await profile_store.save(session, OWNER, "gates", gates(300_000), by="test")
        await session.commit()


async def _the_turn_is_free() -> bool:
    async with asyncio.timeout(1), db.session_factory()() as other:
        await other.execute(select(Opportunity.id).limit(1))  # a writer's transaction: it has the turn at once
        await other.rollback()
    return True


async def test_a_dry_run_in_a_writers_session_holds_no_turn_at_any_page_of_the_roles(js, monkeypatch):
    """Old: the writer's session took the turn at the savepoint and kept it to the end (the other writer timed out).
    New: the plan reads in a reader of its own."""
    await _tightened(10, 12)
    monkeypatch.setattr(regate, "PAGE", 4)
    real, free = regate.placement.load, []

    async def load_then_look(*args, **kwargs):
        got = await real(*args, **kwargs)
        try:
            free.append(await _the_turn_is_free())
        except TimeoutError:
            free.append(False)
        return got

    monkeypatch.setattr(regate.placement, "load", load_then_look)
    async with db.session_factory()() as session:
        report = await regate.run(session, OWNER, cause="a test", today=TODAY, dry_run=True)
        await session.rollback()
    assert free and all(free), f"the turn was held while a page of roles was read: {free}"
    assert (report.postings_stopped, report.roles_stopped) == (10, 12)
    assert await _stopped_in_the_log() == (0, 0), "nothing was kept"


async def test_a_dry_run_reads_the_roles_a_page_at_a_time_and_counts_what_the_real_run_does(js, monkeypatch):
    await _tightened(10, 12)
    monkeypatch.setattr(regate, "PAGE", 5)
    pages = []
    real = regate.placement.load

    async def load(session, owner, roles, purpose):
        pages.append(len(roles))
        return await real(session, owner, roles, purpose)

    monkeypatch.setattr(regate.placement, "load", load)
    async with db.session_factory()() as session:
        dry = await regate.run(session, OWNER, cause="a test", today=TODAY, dry_run=True)
        await session.rollback()
    assert pages == [5, 5, 2], "12 roles, a page of 5 at a time"
    pages.clear()
    async with db.session_factory()() as session:
        real_report = await regate.run(session, OWNER, cause="a test", today=TODAY)
        await session.commit()
    assert dry.as_dict() == real_report.as_dict()


async def test_a_dry_run_gives_the_event_loop_back_while_it_checks_roles(js, monkeypatch):
    await _tightened(0, 6)
    # every step yields, as a pass that has run for a moment does
    monkeypatch.setattr(regate, "Cooperate", lambda: coop.Cooperate(every=0.0))
    yields = []
    real = asyncio.sleep

    async def sleep(seconds, *args):
        yields.append(seconds)
        return await real(seconds, *args)

    monkeypatch.setattr(coop.asyncio, "sleep", sleep)
    async with db.session_factory()() as session:
        await regate.run(session, OWNER, cause="a test", today=TODAY, dry_run=True)
        await session.rollback()
    assert yields.count(0) >= 6, "a role at a time is a step the loop is given back at"


async def test_a_dry_run_ends_between_two_pages_when_the_engine_is_stopping(js, monkeypatch):
    await _tightened(0, 12)
    monkeypatch.setattr(regate, "PAGE", 4)
    pages = []
    real = regate.placement.load

    async def load(session, owner, roles, purpose):
        pages.append(len(roles))
        return await real(session, owner, roles, purpose)

    monkeypatch.setattr(regate.placement, "load", load)
    token = regate._halt_when.set(lambda: len(pages) >= 1)
    try:
        async with db.session_factory()() as session:
            report = await regate.run(session, OWNER, cause="a test", today=TODAY, dry_run=True)
            await session.rollback()
    finally:
        regate._halt_when.reset(token)
    assert report.halted and pages == [4]
    async with db.read_session_factory()() as other:
        assert not (await other.scalars(select(Opportunity).where(Opportunity.status == stages.GATED_OUT))).all()
