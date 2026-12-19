"""One challenger's row on a page reads where its roles stand once (`placement.load`: the unread challengers' reasons
and the read roles the employer gap holds share it; docs/PRD.md 24.15b)."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import delete, select

from app import db
from app.jobsearch import stages
from app.jobsearch.models import Opportunity, StageMove
from app.jobsearch.pipeline import deck as pipeline
from app.jobsearch.pipeline import placement, row, stored_order
from tests.builders import counted, rank_roles
from tests.jobsearch.test_row_lookup_wait import _applied_at, _deck_role, _gap_role, _settings
from tests.support import OWNER


async def _world(deck_fit: int | None):
    """An unread and a read First Impression role at an employer applied to twice within the gap, both ranked 70, and
    with `deck_fit` a deck of one held by a weaker role: a full deck."""
    async with db.session_factory()() as session:
        await _settings(session, days_between_employer_applications=14)
        earlier = Opportunity(owner=OWNER, slug="applied", company="Gap Co", title="Applied Role",
                              status=stages.APPLIED, origin="tracker", match_key="gap co|applied role",
                              created_at=datetime.now(UTC) - timedelta(days=2))
        plain = _applied_at("Gap Co", slug="applied2", days=2)
        unread, read = _gap_role("un"), _gap_role("rd", **counted())
        session.add_all([unread, read, earlier, plain])
        if deck_fit is not None:
            session.add(_deck_role(deck_fit))
        await session.flush()
        await session.execute(delete(StageMove).where(StageMove.role_id.in_([earlier.id, plain.id])))
        for made in (earlier, plain):
            session.add(StageMove(owner=OWNER, role_id=made.id, from_status=stages.READY_TO_LAUNCH,
                                  to_status=stages.APPLIED, at=datetime.now(UTC) - timedelta(days=2)))
        await session.flush()
        await rank_roles(session, {unread.id: 70, read.id: 70})
        await stored_order.settle(session, OWNER)
        await session.commit()
        return unread.id, read.id


@pytest.mark.parametrize("deck_fit", [None, 10], ids=["open seats", "full deck"])
async def test_one_challengers_row_reads_where_its_roles_stand_once(js, monkeypatch, deck_fit):
    unread_id, read_id = await _world(deck_fit)
    loads: list[int] = []
    real = placement.load

    async def counting(session, owner, roles, purpose, **kw):
        loads.append(len(list(roles)))
        return await real(session, owner, roles, purpose, **kw)

    monkeypatch.setattr(placement, "load", counting)
    async with db.session_factory()() as session:
        facts = await row._owner_facts(session, OWNER)
        rows = list((await session.scalars(select(Opportunity).where(
            Opportunity.owner == OWNER, Opportunity.status == stages.FIRST_IMPRESSION))).all())
        got = await row._challenges(session, OWNER, facts, rows)
    assert {unread_id, read_id} <= set(got), "both the unread challenger and the gap-held read have a reason"
    assert got[read_id].code == pipeline.Why.EMPLOYER_GAP
    assert len(loads) == 1, loads
