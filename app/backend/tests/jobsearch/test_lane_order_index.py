"""The order of a lane is read from an index that covers it (migration 0156). Every name and number here is made up."""

from datetime import UTC, datetime

from sqlalchemy import select, text

from app import db
from app.jobsearch import stages
from app.jobsearch.models import Opportunity
from app.jobsearch.pipeline import stored_order
from tests.support import OWNER

NAME = "ix_js_opportunities_owner_status_order"
NOW = datetime(2026, 1, 15, 12, tzinfo=UTC)


async def _plan(session, statuses, queued) -> str:
    statement = (select(Opportunity.id).where(Opportunity.owner == OWNER, Opportunity.status.in_(statuses))
                 .order_by(*stored_order.ordering(queued, NOW.date(), NOW)).limit(50))
    compiled = statement.compile(compile_kwargs={"literal_binds": True})
    rows = (await session.execute(text("EXPLAIN QUERY PLAN " + str(compiled)))).all()
    return "\n".join(str(r[-1]) for r in rows)


async def test_lane_page_is_read_from_a_covering_index(js):
    async with db.session_factory()() as session:
        for n in range(6):
            session.add(Opportunity(owner=OWNER, slug=f"s{n}", match_key=f"k{n}", title=f"Role {n}",
                                    company=f"Firm {n}", status=stages.REJECTED if n % 2 else stages.FIRST_IMPRESSION))
        await session.commit()
        await session.execute(text("ANALYZE"))
        many = await _plan(session, stages.CLOSED, False)
        queued = await _plan(session, (stages.FIRST_IMPRESSION,), True)
    assert f"COVERING INDEX {NAME}" in many, many
    assert f"COVERING INDEX {NAME}" in queued, queued
