"""A code-only read or source item whose page never loads is a counted try, as a listing's and a recording's are (PRD
48.14, 28.5b): it was settled as a browser that was not there, which uses no try, so a page that always timed out came
back every night for ever. A held browser (a restart, memory) still uses none. Fake reader: no browser, no network."""

import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import select

from app import db
from app.jobsearch.browser import code as browser_code
from app.jobsearch.browser import pace as bp
from app.jobsearch.browser import queue as bq
from app.jobsearch.models import BrowserItem, Opportunity
from app.jobsearch.profile import schema as profile_schema
from tests.builders import browser_world
from tests.jobsearch.example_world import example_world  # noqa: F401  (the fixture)
from tests.support import DEFAULT_OWNER as OWNER

pytestmark = pytest.mark.usefixtures("example_world")

NOW = datetime(2026, 10, 9, 22, 0, tzinfo=UTC)
CODE = "code-test0003"
HOST = "careers.northwind1.test"
TIMEOUT = browser_code.BrowserUnavailable(
    "a page of the page browser would not load: Page.goto: Timeout 60000ms exceeded.")


@pytest.fixture(autouse=True)
def chosen(monkeypatch):
    async def instant(seconds):
        return None

    monkeypatch.setattr(browser_code, "sleep", instant)
    yield


async def _tries(monkeypatch, kind: str, fault, turns: int):
    await browser_world(extra_sites=False)

    async def not_made(*args, **kwargs) -> int:
        return 0

    monkeypatch.setattr(bq, "refresh", not_made)

    async def read(*args, **kwargs):
        raise fault

    monkeypatch.setattr(browser_code, "read_by_code", read)
    monkeypatch.setattr(browser_code, "source_by_code", read)
    async with db.session_factory()() as session:
        role = Opportunity(owner=OWNER, slug="role-1", company="Northwind Cooperative", title="Operations Lead",
                           status="followup_needed", origin="scout", match_key="northwind|operations-lead",
                           found=date(2026, 11, 1))
        session.add(role)
        await session.flush()
        session.add(BrowserItem(
            id=uuid.uuid5(uuid.NAMESPACE_URL, "read"), owner=OWNER, kind=kind, target=str(role.id),
            role_id=role.id, link=f"https://{HOST}/jobs/7001", domain=HOST, state="waiting", code_only=True,
            tries=0, next_at=NOW, priority=0, order_at=NOW, created_at=NOW))
        await session.commit()
    bp.code_running(OWNER, True)
    for turn in range(turns):
        await browser_code.code_once(OWNER, CODE, NOW + timedelta(hours=25 * turn))
    async with db.session_factory()() as session:
        return await session.scalar(select(BrowserItem).where(BrowserItem.kind == kind))


@pytest.mark.parametrize("kind", [bp.READ, bp.SOURCE])
async def test_a_code_only_item_whose_page_never_loads_is_given_up_after_the_usual_tries(js, monkeypatch, kind):
    item = await _tries(monkeypatch, kind, TIMEOUT, profile_schema.UNREADABLE_TRIES + 2)
    assert item.tries == profile_schema.UNREADABLE_TRIES
    assert item.state == "stuck" or item.last_result in (bp.UNREADABLE, bp.NOT_FOUND)


async def test_a_code_only_read_whose_page_never_loads_uses_a_try_on_its_first_turn(js, monkeypatch):
    item = await _tries(monkeypatch, bp.READ, TIMEOUT, 1)
    assert item.tries == 1 and item.last_result == bp.UNREADABLE
    assert "would not load" not in (item.last_note or "")


async def test_a_code_only_read_with_the_browser_gone_uses_no_try(js, monkeypatch):
    item = await _tries(monkeypatch, bp.READ, browser_code.BrowserUnavailable("browser has been closed"), 3)
    assert (item.state, item.tries) == ("waiting", 0)
