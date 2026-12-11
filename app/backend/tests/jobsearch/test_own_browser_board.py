"""A board only its own browser reads (the owner, 2026-11-19: "Use camoufox" for the board; since 2026-11-24 the page
browser is the only other browser): the page browser never loads a page of its hosts, the queue never hands such an item
to a session or makes a map, scan or recording of it, and Go opens its address like any other. A board is one whose
runbook has a `reader` hook: its own code reads it. Every site here is made up."""

import types
import uuid
from datetime import UTC, datetime

import pytest

from app import db
from app.jobsearch.browser import code as bc
from app.jobsearch.browser import go_checks, takeable
from app.jobsearch.browser import pace as bp
from app.jobsearch.browser import queue as bq
from app.jobsearch.browser import reader as br
from app.jobsearch.browser.takeable import Taker
from app.jobsearch.models import BrowserItem, Opportunity
from app.sites import registry
from app.sites.registry import Registry
from app.sites.schema import Runbook
from tests.support import DEFAULT_OWNER as OWNER

NOW = datetime(2026, 10, 9, 22, 0, tzinfo=UTC)
OWN = "https://www.ownbrowser.test/jobs/view/123456/"
EMPLOYER = "https://careers.acme.example.test/jobs/product-lead-4471"


def _doc(key: str, host: str, **over) -> dict:
    return {"schema": 1, "key": key, "name": key.title(), "kind": "board", "hosts": [host], **over}


@pytest.fixture(autouse=True)
def _every_hour_is_ticked(monkeypatch):
    """Since 2.44.0 a board's page reads follow the Read the employers' boards grid (PRD 25.10), no longer any hour;
    these tests are about what the queue hands out, so every hour is ticked here (the grid's own tests:
    `test_browser_queue_grid.py`)."""
    from app.jobsearch.work import hours as night

    monkeypatch.setattr(night, "in_ticked", lambda s, mission, now=None: True)


@pytest.fixture
def own_browser_board():
    """A made-up board that only its own browser reads, and a plain one."""
    real = registry.current()
    made = [Runbook.model_validate(_doc("ownbrowser", "ownbrowser.test", reader="ownbrowserfeed",
                                        read_hosts=["feed.ownbrowser.test"])),
            Runbook.model_validate(_doc("plainboard", "plainboard.test"))]
    reg = Registry([*real.runbooks, *made], real.problems, restricted_present=real.restricted_present,
                   terms=real._terms, hook_folder=real._hook_folder)
    with registry.replaced(reg) as active:
        yield active


# --- the runbook and the registry --------------------------------------------------------------------------


def test_a_runbook_has_no_field_that_names_a_browser():
    assert "browser" not in Runbook.model_fields
    with pytest.raises(ValueError):
        Runbook.model_validate(_doc("a", "a.test", browser="camoufox"))


def test_the_registry_gives_the_hosts_only_the_boards_own_browser_reads_and_what_is_under_them(own_browser_board):
    assert {"ownbrowser.test", "feed.ownbrowser.test"} <= set(registry.own_browser_hosts())
    assert "plainboard.test" not in registry.own_browser_hosts()
    for link in (OWN, "https://ownbrowser.test/x", "https://feed.ownbrowser.test/a", "ownbrowser.test"):
        assert registry.own_browser(link), link
    for link in ("https://plainboard.test/jobs/1", "https://notownbrowser.test/", EMPLOYER, "", None,
                 "https://example.test/ownbrowser.test"):
        assert not registry.own_browser(link), link


# --- the page browser --------------------------------------------------------------------------------------


async def test_a_page_of_such_a_host_is_never_opened_in_the_page_browser(own_browser_board, monkeypatch):
    from app.jobsearch.browser import camoufox

    def never():
        raise AssertionError("a tab of the page browser was asked for")

    monkeypatch.setattr(camoufox, "shared", never)
    with pytest.raises(bc.BrowserUnavailable):
        await bc.open_page(OWN)


async def test_a_sessions_digest_of_such_a_page_is_refused_before_anything_is_loaded(own_browser_board, monkeypatch):
    held = types.SimpleNamespace(id=uuid.uuid4(), domain="ownbrowser.test", link=OWN)

    async def touch(session, owner, now):
        return held, None

    async def never(*args, **kwargs):
        raise AssertionError("the page was asked for")

    monkeypatch.setattr(bc.browser_leases, "touch", touch)
    monkeypatch.setattr(bc, "open_page", never)
    monkeypatch.setattr(bc.browser_door, "page_turn", never)
    with pytest.raises(bp.BrowserWorkError, match="not for this browser"):
        await bc.page_digest(None, OWNER, OWN, NOW)  # type: ignore[arg-type]


# --- the queue -------------------------------------------------------------------------------------------------------


def _item(key: str, link: str, domain: str, *, kind: str = bp.SOURCE) -> BrowserItem:
    return BrowserItem(
        id=uuid.uuid5(uuid.NAMESPACE_URL, key), owner=OWNER, kind=kind, target=key, link=link, domain=domain,
        state="waiting", tries=0, next_at=NOW, priority=0, order_at=NOW, created_at=NOW)


async def _offered(taker: Taker) -> list[str]:
    async with db.session_factory()() as session:
        return sorted(row.target for row, _ in await takeable.ask(session, taker, NOW))


async def test_such_an_item_is_the_app_codes_to_try_and_no_session_is_ever_handed_it(js, own_browser_board,
                                                                                    monkeypatch):
    monkeypatch.setattr(takeable, "feed_reading", lambda: False)
    monkeypatch.setattr(takeable, "board_unusable", lambda: None)  # the real board's own browser is no part of this
    async with db.session_factory()() as session:
        session.add_all([_item("own-source", OWN, "ownbrowser.test"),
                         _item("own-read", OWN, "ownbrowser.test", kind=bp.READ),
                         _item("plain-source", "https://www.plainboard.test/jobs/1", "plainboard.test")])
        await session.commit()
    kinds = (bp.SOURCE, bp.READ)
    assert takeable.code_first(_item("x", OWN, "ownbrowser.test")), "tried by the app's code, or it waits"
    session_taker = Taker(OWNER, bp.WORKER, kinds, owners_only=False)
    assert await _offered(session_taker) == ["plain-source"], "a session is handed none of the site's items"
    code_taker = Taker(OWNER, bp.WORKER, kinds, code_first=True, owners_only=False)
    # changed 2026-11-25 (PRD 32.3a): a plain board's listing is the code's first too (it finds where Apply leads)
    assert await _offered(code_taker) == ["own-read", "own-source", "plain-source"]


async def test_no_map_and_no_scan_is_made_of_such_a_site_and_one_of_another_site_still_is(js, own_browser_board,
                                                                                         monkeypatch):
    async def none(*args, **kwargs):
        return []

    async def learn(session, owner, sites):
        return dict(sites)

    async def recipe(session, site):
        return {"kind": "x"}

    monkeypatch.setattr(bq.sourcing, "source_held", none)
    monkeypatch.setattr(br, "note_no_link", none)
    monkeypatch.setattr(br, "to_learn", learn)
    monkeypatch.setattr(br, "browser_recipe", recipe)
    monkeypatch.setattr(br, "recorded_portal", lambda rows: None)
    sites = {"ownbrowser.test": [types.SimpleNamespace(url=OWN, learn_tried_at=None, added_by="app")],
             "other.example.test": [types.SimpleNamespace(url="https://other.example.test/jobs", learn_tried_at=None,
                                                         added_by="app")]}
    async with db.session_factory()() as session:
        wanted = await bq._wanted(session, OWNER, sites)  # type: ignore[arg-type]
    assert sorted((kind, target) for kind, target in wanted if kind in (bp.MAP, bp.SCAN)) == [
        (bp.MAP, "other.example.test"), (bp.SCAN, "other.example.test")]


# --- nothing waits for the board's sign-in (the owner, 2026-11-27) ----------------------------------------------------


def _spec(kind: str, link: str) -> dict:
    return {"link": link, "domain": "x.test"}


def test_while_the_boards_browser_is_unusable_its_items_are_not_queued_and_the_others_are(own_browser_board,
                                                                                         monkeypatch):
    """"I'm not going to sign in. Either we use the public or we avoid it": a `source`, `read` or `listing` of the
    board's own posting page, which only the signed-in browser reads, is not queued (a waiting one is dropped by the
    plan); an item with a public path, an employer's page and another board's are."""
    public = {"on": False}
    guest = types.SimpleNamespace(public_path=lambda kind, settings: public["on"] and kind != bp.LISTING)
    monkeypatch.setattr(takeable, "board_unusable", lambda: guest)
    wanted = {(bp.SOURCE, "a"): _spec(bp.SOURCE, OWN), (bp.READ, "b"): _spec(bp.READ, OWN),
              (bp.LISTING, "c"): _spec(bp.LISTING, OWN),
              (bp.SOURCE, "d"): _spec(bp.SOURCE, EMPLOYER),
              (bp.SOURCE, "e"): _spec(bp.SOURCE, "https://www.plainboard.test/jobs/1")}
    assert sorted(t for _, t in takeable.without_sign_in_waits(wanted, None)) == ["d", "e"]
    public["on"] = True  # the owner switched the public guest read on: a source and a read have a way, a listing none
    assert sorted(t for _, t in takeable.without_sign_in_waits(wanted, None)) == ["a", "b", "d", "e"]
    monkeypatch.setattr(takeable, "board_unusable", lambda: None)  # signed in: nothing changes
    assert takeable.without_sign_in_waits(wanted, None) == wanted


async def test_the_plan_drops_a_waiting_item_that_waited_for_the_sign_in_and_makes_it_again_when_usable(
        js, own_browser_board, monkeypatch):
    async def none(*args, **kwargs):
        return []

    role_id = uuid.uuid4()

    async def board_roles(session, owner, sites, *, held=None):
        return [{"role_id": str(role_id), "site": None, "link": OWN, "order_at": NOW, "first": False,
                 "origin": "scout", "backlog": False}]

    monkeypatch.setattr(bq.sourcing, "source_held", none)
    monkeypatch.setattr(br, "note_no_link", none)
    monkeypatch.setattr(br, "board_roles", board_roles)
    monkeypatch.setattr(br, "listing_roles", none)
    monkeypatch.setattr(br, "to_read_added", none)
    monkeypatch.setattr(br, "to_read_in_full", none)
    monkeypatch.setattr(br, "to_read_at_source", none)
    monkeypatch.setattr(br, "to_learn", lambda session, owner, sites: _empty())
    monkeypatch.setattr(go_checks, "browser_checks", none)
    guest = types.SimpleNamespace(public_path=lambda kind, settings: False)
    monkeypatch.setattr(takeable, "board_unusable", lambda: guest)
    async with db.session_factory()() as session:
        assert (bp.SOURCE, str(role_id)) not in await bq._wanted(session, OWNER, {})  # type: ignore[arg-type]
    monkeypatch.setattr(takeable, "board_unusable", lambda: None)
    async with db.session_factory()() as session:
        assert (bp.SOURCE, str(role_id)) in await bq._wanted(session, OWNER, {})  # type: ignore[arg-type]


async def _empty() -> dict:
    return {}


# --- Go --------------------------------------------------------------------------------------------------------------


def _role(**kw) -> Opportunity:
    return Opportunity(owner=OWNER, slug="x", company="X", title="T", **kw)


def test_go_opens_the_employers_address_for_a_role_found_on_such_a_site_and_the_boards_own_when_none(own_browser_board):
    found = _role(url=OWN, apply_url=OWN, source_url=EMPLOYER, source_kind="employer")
    assert go_checks.link_of(found) == EMPLOYER
    on_board_only = _role(url=OWN, apply_url=OWN)
    assert go_checks.link_of(on_board_only) == OWN, "the owner's own browser opens it"
    other = _role(url="https://www.plainboard.test/jobs/1")
    assert go_checks.link_of(other) == other.url
    assert go_checks.link_of(_role()) is None, "no address at all is no link"
