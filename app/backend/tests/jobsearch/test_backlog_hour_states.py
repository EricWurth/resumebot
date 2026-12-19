"""`takeable.backlog` settles the taker's hour state once (`Taker.decided`) and reads its answers from it: the count and
the since of what waits for a worker, in each of the four states of the hour (outside the ticked hours, inside them,
outside them while the owner has started the kind, inside them with the night's budget spent)."""

from datetime import timedelta

import pytest

from app import db
from app.jobsearch.browser import pace as bp
from app.jobsearch.browser import takeable
from app.jobsearch.pool import budget
from app.jobsearch.pool import core as pool
from app.jobsearch.work import hours as night
from tests.jobsearch.made_up_sites_b import made_up_boards  # noqa: F401 (used through pytestmark)
from tests.jobsearch.test_takeable import NOW, OWNER, _item, _no_reader, _seed

pytestmark = pytest.mark.usefixtures("made_up_boards")

WAITED = NOW - timedelta(hours=3)


async def _backlog(worker: str) -> takeable.Backlog:
    async with db.session_factory()() as session:
        return await takeable.backlog(session, OWNER, worker, NOW)


# (in a ticked hour, the owner started the kind, the budget is spent) -> (scans, maps) counted
STATES = {
    "outside the hours": ((False, False, False), (2, 0)),
    "inside the hours": ((True, False, False), (3, 2)),
    "outside, the owner started the kind": ((False, True, False), (3, 2)),
    "inside, the budget spent": ((True, False, True), (3, 1)),
}


@pytest.mark.parametrize("state", list(STATES))
async def test_backlog_counts_the_same_in_each_of_the_four_hour_states(js, monkeypatch, state):
    _no_reader(monkeypatch)
    await _seed(_item("owners-scan", kind=bp.SCAN, domain="alpha.test", priority=0),
                _item("own-read", kind=bp.READ, domain="beta.test", priority=0),
                _item("apps-scan", kind=bp.SCAN, domain="gamma.test", priority=2),
                _item("apps-map", kind=bp.MAP, domain="delta.test", priority=1),
                _item("owners-map", kind=bp.MAP, domain="epsilon.test", priority=0))
    (ticked, running, spent), (scans, maps) = STATES[state]
    monkeypatch.setattr(night, "in_ticked", lambda s, mission, now=None: ticked)

    async def owner_running(session, owner, worker, now=None):
        return running

    async def hold(session, owner, now=None):
        return "the nightly budget is reached" if spent else None

    monkeypatch.setattr(pool, "owner_running", owner_running)
    monkeypatch.setattr(budget, "hold", hold)
    got = await _backlog(bp.WORKER)
    assert got.count == scans, state
    assert got.since == NOW, state
    assert (await _backlog(bp.PATHFINDER)).count == maps, state
