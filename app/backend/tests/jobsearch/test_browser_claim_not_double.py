# ruff: noqa: F811  (the js fixture is imported)

"""A browser item is never named by two claims, nor by a claim while the code worker (or a session) holds its lease: a
session started for a claim that names a held item finds nothing and ends empty, a whole session start wasted
(docs/PRD.md 47, the owner, 2026-12-08, bug hunt). Every site here is made up (`.test`)."""

import uuid
from datetime import UTC, datetime

from app import db
from app.jobsearch.models import BrowserItem
from app.jobsearch.work import hand_outs
from tests.support import DEFAULT_OWNER as OWNER
from tests.support import js  # noqa: F401  (a fixture, used by name)

NOW = datetime(2026, 12, 8, 3, 0, tzinfo=UTC)


def _item(state: str = "waiting") -> BrowserItem:
    return BrowserItem(id=uuid.uuid4(), owner=OWNER, kind="read", target=str(uuid.uuid4()),
                       link="https://careers.example.test/job/1", domain="careers.example.test", state=state, tries=0,
                       next_at=NOW, priority=0, order_at=NOW, code_only=False, created_at=NOW)


async def test_a_claim_does_not_name_an_item_already_in_a_live_claim_of_another_runner(js):
    async with db.session_factory()() as session:
        row = _item()
        session.add(row)
        await session.flush()
        first = await hand_outs.claim(session, OWNER, hand_outs.BROWSER_READER, [row.id], "runner-a", NOW)
        second = await hand_outs.claim(session, OWNER, hand_outs.BROWSER_READER, [row.id], "runner-b", NOW)
    assert first is not None
    assert second is None, "the item is claimed for runner-a: a second claim must not name it"


async def test_a_claim_does_not_name_an_item_whose_lease_the_code_worker_holds(js):
    async with db.session_factory()() as session:
        leased, free = _item("leased"), _item()
        session.add_all([leased, free])
        await session.flush()
        row = await hand_outs.claim(session, OWNER, hand_outs.BROWSER_READER, [leased.id, free.id], "runner-a", NOW)
    assert row is not None
    assert row.items == [str(free.id)]
