"""The search round's follow step does not hold the writer's turn across the whole pass. It is a step of the round and
of the night's read; in the round it used to run inside the process engine's call, where nothing could be committed
(`db.holding`), so one pass read and wrote every board-only role in one transaction (found 2026-12-01: 9 to 20 minutes
of the file's one turn, and the browser readers waiting behind it). Now the round stops at the step and the caller
runs it outside the call (`process.run_deferred`), where `follow_roles` commits in short turns. Every name here is made
up; nothing reaches the network."""

import pytest
from sqlalchemy import select

from app import db
from app.jobsearch import process
from app.jobsearch.employers import follow as ep
from app.jobsearch.models import Opportunity, SearchRun
from tests.builders import run_round
from tests.jobsearch.example_world import example_world  # noqa: F401  (the fixture)
from tests.jobsearch.test_employer_posting import BOARD
from tests.jobsearch.test_follow_roles_cheap import _board_only_roles
from tests.support import reported

pytestmark = pytest.mark.usefixtures("example_world")

WAITING_ROLES = 45


async def test_a_round_follows_board_only_roles_with_a_free_session_in_several_turns(js, transactions, monkeypatch):
    await _board_only_roles(WAITING_ROLES)
    seen = []
    real = ep.follow_roles

    async def watched(session, owner):
        before = len([t for t in transactions.ended if transactions.writes(t)])
        result = await real(session, owner)
        turns = len([t for t in transactions.ended if transactions.writes(t)]) - before
        seen.append((db.can_release(session), turns, result))
        return result

    monkeypatch.setattr(ep, "follow_roles", watched)
    run_id = await run_round([reported("Fabrikam", "Platform Lead", url=BOARD, board="Exboard")])
    assert len(seen) == 1
    free, turns, result = seen[0]
    assert free, "the step runs outside the engine's call, where the session can let the turn go"
    assert turns >= 2, "the follow commits as it goes, not once at the end"
    assert result["followed"] == WAITING_ROLES
    async with db.session_factory()() as session:
        run = await session.get(SearchRun, run_id)
        assert run.status == "done" and run.summary
        roles = (await session.scalars(select(Opportunity).where(Opportunity.slug.like("pm-%")))).all()
        assert all(r.url != r.board_url for r in roles), "every board-only role was followed to its own posting"


def test_only_the_round_engine_stops_at_the_follow_step():
    assert "jobs.follow_postings" in process.round_engine().deferred
    assert process.engine().deferred == frozenset(), "the night's read and every other caller run it as before"
