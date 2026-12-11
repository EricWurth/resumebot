"""A followed board whose own browser cannot be used (signed out, or not set up) hands out no item only that browser
can read (PRD 48.20; the owner, 2026-11-23: signed out, "use the public options", the rest waits quietly). Before,
the code worker leased such an item about every 40 seconds just to put it back (112 times on 2026-11-23). Every site
here is made up (`.test`) and the board's reader is a stub."""

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app import db
from app.jobsearch.browser import pace as bp
from app.jobsearch.browser import takeable
from app.jobsearch.browser.takeable import Taker
from app.jobsearch.models import BrowserDomain, BrowserItem
from app.sites import registry
from app.sites.registry import Registry
from app.sites.schema import Runbook
from app.timeutil import aware
from tests.support import DEFAULT_OWNER as OWNER

NOW = datetime(2026, 11, 23, 22, 0, tzinfo=UTC)
BOARD = "ownbrowserboard.test"  # a board whose pages only its own browser loads, followed to the employer
PLAIN = "plainboard.test"
EMPLOYER = "careers.employer.test"


@pytest.fixture(autouse=True)
def _every_hour_is_ticked(monkeypatch):
    """Since 2.44.0 a board's page reads follow the Read the employers' boards grid (PRD 25.10), no longer any hour;
    these tests are about what the queue hands out, so every hour is ticked here (the grid's own tests:
    `test_browser_queue_grid.py`)."""
    from app.jobsearch.work import hours as night

    monkeypatch.setattr(night, "in_ticked", lambda s, mission, now=None: True)


@pytest.fixture
def world():
    reg = Registry([
        Runbook.model_validate({"schema": 1, "key": "own", "name": "Own", "kind": "board", "hosts": [BOARD],
                                "reader": "ownfeed", "follow_to_employer": True}),
        Runbook.model_validate({"schema": 1, "key": "plain", "name": "Plain", "kind": "board", "hosts": [PLAIN]}),
    ], (), restricted_present=True, terms=())
    with registry.replaced(reg):
        yield reg


class Board:
    """The board's reader as a stub: the own browser usable or not, and which kinds have a public path."""

    def __init__(self, monkeypatch, usable: bool, public=()):
        self.usable, self.public = usable, tuple(public)
        own_reader = SimpleNamespace(own_browser=lambda: self.usable)
        guest = SimpleNamespace(public_path=lambda kind, settings: kind in self.public, reader_now=lambda: None)
        parts = {"signed_in": own_reader, "guest": guest}
        monkeypatch.setattr(registry, "board_reader", lambda part=None: parts.get(part))


def _item(domain: str, link: str, kind: str = bp.LISTING) -> BrowserItem:
    return BrowserItem(id=uuid.uuid4(), owner=OWNER, kind=kind, target=str(uuid.uuid4()), link=link, domain=domain,
                       state="waiting", tries=0, next_at=NOW, priority=0, order_at=NOW, code_only=False,
                       created_at=NOW)


async def _offered() -> list[BrowserItem]:
    async with db.session_factory()() as session:
        return [row for row, _ in await takeable.ask(session, Taker.code(OWNER), NOW)]


async def _seed(*rows: BrowserItem) -> None:
    async with db.session_factory()() as session:
        session.add_all(rows)
        await session.commit()


async def test_while_the_board_browser_is_unusable_its_items_are_not_handed_out(js, world, monkeypatch):
    Board(monkeypatch, usable=False)
    await _seed(_item(BOARD, f"https://{BOARD}/jobs/view/700001/"))
    assert await _offered() == []


async def test_when_it_is_usable_the_next_ask_hands_the_item_out(js, world, monkeypatch):
    board = Board(monkeypatch, usable=False)
    await _seed(_item(BOARD, f"https://{BOARD}/jobs/view/700001/"))
    assert await _offered() == []
    board.usable = True  # the owner signed in: nothing was cached
    assert [r.domain for r in await _offered()] == [BOARD]


async def test_a_gated_item_is_not_leased_and_its_clock_is_untouched_and_no_driver_is_called(js, world, monkeypatch):
    Board(monkeypatch, usable=False)
    await _seed(_item(BOARD, f"https://{BOARD}/jobs/view/700001/"))
    from app.jobsearch.browser import code as browser_code

    async def driver_called(*args, **kwargs):
        raise AssertionError("a driver was asked")

    monkeypatch.setattr(browser_code, "listing_by_code", driver_called)
    assert await browser_code.code_once(OWNER, "code-gate0001", NOW) is False
    async with db.session_factory()() as session:
        [row] = (await session.scalars(select(BrowserItem))).all()
        domains = (await session.scalars(select(BrowserDomain))).all()
    assert (row.state, row.tries, row.leased_by) == ("waiting", 0, None)
    assert aware(row.next_at) == NOW, "the item's clock is untouched"
    assert all(d.next_page_at is None for d in domains), "no page gap was taken"


async def test_an_item_of_the_board_with_a_public_path_is_handed_out_while_it_is_unusable(js, world, monkeypatch):
    Board(monkeypatch, usable=False, public=(bp.READ,))
    await _seed(_item(BOARD, f"https://{BOARD}/jobs/view/700001/", bp.READ),
                _item(BOARD, f"https://{BOARD}/jobs/view/700002/", bp.LISTING))
    assert [r.kind for r in await _offered()] == [bp.READ]


async def test_an_item_whose_link_is_already_an_employers_page_is_handed_out_while_it_is_unusable(
        js, world, monkeypatch):
    Board(monkeypatch, usable=False)
    await _seed(_item(BOARD, f"https://{EMPLOYER}/jobs/1", bp.SOURCE))
    assert [r.link for r in await _offered()] == [f"https://{EMPLOYER}/jobs/1"]


async def test_an_item_of_another_site_is_handed_out_first_while_the_board_is_unusable(js, world, monkeypatch):
    Board(monkeypatch, usable=False)
    await _seed(_item(BOARD, f"https://{BOARD}/jobs/view/700001/"), _item(PLAIN, f"https://{PLAIN}/jobs/1", bp.READ))
    assert [r.domain for r in await _offered()] == [PLAIN]


async def test_with_no_board_reader_the_hold_is_off(js, world, monkeypatch):
    monkeypatch.setattr(registry, "board_reader", lambda part=None: None)  # a public install
    await _seed(_item(BOARD, f"https://{BOARD}/jobs/view/700001/"))
    assert [r.domain for r in await _offered()] == [BOARD]


async def test_the_items_held_for_the_sign_in_are_no_stall(js, world, monkeypatch):
    board = Board(monkeypatch, usable=False)
    await _seed(_item(BOARD, f"https://{BOARD}/jobs/view/700001/", bp.READ))
    async with db.session_factory()() as session:
        assert (await takeable.backlog(session, OWNER, bp.WORKER, NOW)).count == 0
    board.usable = True
    async with db.session_factory()() as session:
        assert (await takeable.backlog(session, OWNER, bp.WORKER, NOW)).count == 1
