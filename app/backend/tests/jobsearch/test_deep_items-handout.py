"""The browser queue's hand-out, from the deep review: the read before the lock takes no turn, a session is told to
wait for an item a natural gap away, the owner's try leases a saved-search read as long as the code worker does, takes
nothing in a group an unstarted claim holds, and a heartbeat for a stopped site loads nothing. Every name is made up,
and no test reaches the network."""

import uuid
from datetime import timedelta

import pytest

from app import db
from app.jobsearch import posting_link
from app.jobsearch.browser import items as bd
from app.jobsearch.browser import pace as bp
from app.jobsearch.models import BrowserDomain, BrowserItem
from app.jobsearch.work import hand_outs
from tests.builders import WORKER, browser_world, in_session, items, next_item
from tests.jobsearch.test_browser_work import NOW, _refresh, _role, _sourced
from tests.support import DEFAULT_OWNER as OWNER

pytestmark = pytest.mark.usefixtures("the_queue_is_made_before_a_hand_out")


async def _world(*hosts: str) -> list[uuid.UUID]:
    await browser_world(extra_sites=False, learned=False)
    roles = [await _role(i, url=f"https://{host}/jobs/{i}", board_url=None) for i, host in enumerate(hosts, 1)]
    await _refresh()
    return roles


async def _pace_at(host: str, seconds: int) -> None:
    async with db.session_factory()() as session:
        session.add(BrowserDomain(owner=OWNER, domain=host, blocks=0, next_page_at=NOW + timedelta(seconds=seconds)))
        await session.commit()


async def test_the_read_before_the_lock_is_made_on_a_reader_not_the_callers_session(js, monkeypatch):
    await _world("careers.company1-like.test")
    seen = []
    real = bd._look

    async def spy(session, *args):
        seen.append(session)
        return await real(session, *args)

    monkeypatch.setattr(bd, "_look", spy)
    callers = []

    async def work(session):
        callers.append(session)
        return await bd.next_item(session, OWNER, now=NOW)

    got = await in_session(WORKER, work)
    assert got["item"]["kind"] == "source"
    assert seen and seen[0] is not callers[0]


async def test_a_session_is_told_to_wait_for_an_item_whose_domain_is_a_natural_gap_away(js):
    host = "careers.company1-like.test"
    await _world(host)
    await _pace_at("company1-like.test", 90)
    got = await next_item(WORKER, NOW)
    assert got.get("wait_seconds") == 90, got


async def test_a_wait_is_asked_in_parts_of_at_most_four_minutes(js):
    host = "careers.company1-like.test"
    await _world(host)
    await _pace_at("company1-like.test", 400)
    got = await next_item(WORKER, NOW)
    assert got.get("wait_seconds") == 240, got
    assert "evaluate_script" not in got["next"]


async def test_a_session_is_still_stopped_when_the_only_item_waits_for_its_own_later_time(js):
    await _world("careers.company1-like.test")
    (row,) = await items(kind="source")
    async with db.session_factory()() as session:
        (await session.get(BrowserItem, row.id)).next_at = NOW + timedelta(minutes=5)
        await session.commit()
    got = await next_item(WORKER, NOW)
    assert got.get("stop") is True


async def test_the_owners_try_leases_a_saved_search_read_as_long_as_the_code_worker_does(js, monkeypatch):
    await browser_world(extra_sites=False)
    role = await _sourced(1)
    await _refresh()
    (row,) = await items(kind="read", target=str(role))
    monkeypatch.setattr(posting_link, "search_state", lambda link: object())
    monkeypatch.setattr(bp, "timebox", lambda settings, kind, link: timedelta(minutes=15))
    async with db.session_factory()() as session:
        got = await bd.code_take(session, OWNER, "code-owner01", NOW, only=row.id)
        await session.commit()
    assert got is not None and got.kind == "read"
    assert got.lease_until.replace(tzinfo=None) == (NOW + bd.LEASE + timedelta(minutes=15)).replace(tzinfo=None)


async def test_the_owners_try_takes_nothing_in_a_group_an_unstarted_claim_holds(js):
    host = "careers.company1-like.test"
    first, second = await _world(host, host)
    one, two = await items(kind="source", target=str(first)), await items(kind="source", target=str(second))
    claimed, other = one[0], two[0]

    async def claim(session):
        return await hand_outs.claim(session, OWNER, hand_outs.BROWSER_READER, [claimed.id], "runner-x", NOW)

    await in_session(WORKER, claim)
    async with db.session_factory()() as session:
        assert await bd.code_take(session, OWNER, "code-owner01", NOW, only=other.id) is None
        await session.rollback()


async def test_a_heartbeat_for_a_site_stopped_after_the_lease_loads_nothing_and_returns_the_item(js):
    host = "careers.company1-like.test"
    await _world(host)
    got = await next_item(WORKER, NOW)
    assert got["item"]["kind"] == "source"
    async with db.session_factory()() as session:
        session.add(BrowserDomain(owner=OWNER, domain=host, blocks=1, stopped_at=NOW, stopped_for="403",
                                  stopped_until=NOW + timedelta(hours=24)))
        await session.commit()
    beat = await in_session(WORKER, lambda s: bd.heartbeat(s, OWNER, NOW + timedelta(seconds=5)))
    assert beat["holding"] is False and beat["item_returned"] is True
    (row,) = await items(kind="source")
    assert row.state == "waiting" and row.leased_by is None
