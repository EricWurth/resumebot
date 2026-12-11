# ruff: noqa: F811  (the door and slept fixtures are imported)
"""A browser session's pace wait fits its item, and the door never holds a call silent for long (2026-12-06, found
tracing costly browser sessions: 20 of 24 empty-handed ones had their item expire under a pace wait, 45 of 502 had a
call abandoned by the client after 300 silent seconds, 16 fired several page digests at once, 9 had a batch refused
for its size). Every name is made up; nothing reaches a browser or the network."""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app import db
from app.jobsearch.browser import items as bd
from app.jobsearch.browser import mcp as browser_mcp
from app.jobsearch.browser import pace as bp
from app.jobsearch.models import BrowserAttempt, BrowserItem
from app.timeutil import aware
from tests.builders import (
    DEFAULT_OWNER,
    ONE,
    WORKER,
    browser_card,
    browser_world,
    in_session,
    items,
    lease,
    scan_hand_in,
)
from tests.jobsearch.example_world import example_world  # noqa: F401  (the fixture)
from tests.jobsearch.test_browser_door import door, slept  # noqa: F401  (the fixtures)

pytestmark = pytest.mark.usefixtures("the_queue_is_made_before_a_hand_out", "map_window_open", "example_world")

NOW = datetime(2026, 10, 9, 22, 0, tzinfo=UTC)
DOMAIN = ONE
ADDRESS = f"https://www.{ONE}/jobs/1"


async def _held(*, box: timedelta | None, pace_at: datetime | None, at: datetime = NOW) -> BrowserItem:
    """A scan item leased to the worker, with a time box (None: a map's, none) and its domain's pace set."""
    await browser_world(extra_sites=False)
    await lease(bp.SCAN, ONE, WORKER, at)
    row = (await items(kind="scan"))[0]
    async with db.session_factory()() as session:
        held = await session.get(BrowserItem, row.id)
        held.due_by = at + box if box is not None else None
        if pace_at is not None:
            (await bp.group_pace(session, DEFAULT_OWNER, held.domain)).next_page_at = pace_at
        await session.commit()
    return (await items(kind="scan"))[0]


async def _heartbeat(now: datetime) -> dict:
    return await in_session(WORKER, lambda s: bd.heartbeat(s, DEFAULT_OWNER, now))


async def _attempts() -> list[str]:
    async with db.session_factory()() as session:
        return list((await session.scalars(select(BrowserAttempt.note))).all())


async def _group_next(domain: str) -> datetime | None:
    async with db.session_factory()() as session:
        return aware((await bp.group_pace(session, DEFAULT_OWNER, domain)).next_page_at)


# --- 1: the pace wait fits the item's box ----------------------------------------------------------------------------


async def test_a_heartbeat_whose_pace_outlasts_the_box_returns_the_item_with_no_try(js):
    later = NOW + timedelta(hours=1)
    row = await _held(box=timedelta(minutes=5), pace_at=later)
    reply = await _heartbeat(NOW)
    assert reply["holding"] is False and reply["item_returned"] is True and "browser.next_item" in reply["next"]
    back = (await items(kind="scan"))[0]
    assert (back.state, back.tries, back.leased_by, back.due_by) == ("waiting", 0, None, None)
    assert aware(back.next_at) >= later, "held to when the domain is free"
    assert await _attempts() == [], "no attempt row, so no 'timed out' try"
    assert await _group_next(row.domain) == later, "nothing was reserved"


async def test_a_heartbeat_whose_pace_leaves_the_box_room_is_reserved_and_waited_as_before(js):
    row = await _held(box=timedelta(minutes=10), pace_at=NOW + timedelta(seconds=90))
    reply = await _heartbeat(NOW)
    assert reply["holding"] is True and reply["wait_ms"] == 90_000 and "item_returned" not in reply
    assert (await items(kind="scan"))[0].state == "leased"
    assert await _group_next(row.domain) > NOW + timedelta(seconds=90), "the next slot was reserved"


async def test_a_wait_that_leaves_less_than_the_margin_of_the_box_is_not_taken(js):
    await _held(box=timedelta(seconds=100), pace_at=NOW + timedelta(seconds=90))
    assert (await _heartbeat(NOW))["item_returned"] is True


async def test_an_item_with_no_box_is_never_returned_for_its_pace(js):
    await _held(box=None, pace_at=NOW + timedelta(hours=1))
    reply = await _heartbeat(NOW)
    assert reply["holding"] is True and reply["wait_ms"] == 3_600_000


async def test_a_digest_pace_that_outlasts_the_box_returns_the_item_and_reserves_nothing(js):
    later = NOW + timedelta(hours=1)
    row = await _held(box=timedelta(minutes=5), pace_at=later)
    fits = await in_session(WORKER, lambda s: bd.digest_turn_fits(s, DEFAULT_OWNER, ADDRESS, NOW))
    assert fits is False
    assert (await items(kind="scan"))[0].state == "waiting" and (await items(kind="scan"))[0].tries == 0
    assert await _group_next(row.domain) == later


async def test_a_digest_pace_the_box_can_wait_out_is_only_peeked_here(js):
    soon = NOW + timedelta(seconds=60)
    row = await _held(box=timedelta(minutes=10), pace_at=soon)
    fits = await in_session(WORKER, lambda s: bd.digest_turn_fits(s, DEFAULT_OWNER, ADDRESS, NOW))
    assert fits is True and (await items(kind="scan"))[0].state == "leased"
    assert await _group_next(row.domain) == soon, "the digest reserves its own turn, so none is taken twice"


async def test_the_door_closes_the_sessions_page_when_its_item_goes_back(js, door, slept, monkeypatch):
    await _held(box=timedelta(minutes=5), pace_at=datetime.now(UTC) + timedelta(hours=1), at=datetime.now(UTC))
    closed: list[str] = []

    async def close(sid):
        closed.append(sid)

    monkeypatch.setattr(browser_mcp.session_tools, "close_session", close)
    reply = await browser_mcp.browser_heartbeat(door)
    assert reply["item_returned"] is True and closed == [WORKER] and slept == []


# --- 2: no call is held silent near the client's 300 seconds --------------------------------------------------------


async def test_a_heartbeat_wait_past_the_hold_limit_is_answered_early_and_the_rest_held_by_the_next_call(
        js, door, slept, monkeypatch):
    row = await _held(box=None, pace_at=datetime.now(UTC) + timedelta(seconds=500), at=datetime.now(UTC))
    clock = {"t": datetime.now(UTC)}
    monkeypatch.setattr(browser_mcp, "utc_now", lambda: clock["t"])
    first = await browser_mcp.browser_heartbeat(door)
    assert slept == [browser_mcp.HOLD_MAX], "held 240 seconds, not 500"
    assert 250_000 < first["wait_ms"] <= 260_000 and first["waited_ms"] == 240_000
    assert "browser.heartbeat again" in first["next"]
    reserved = await _group_next(row.domain)
    clock["t"] += timedelta(seconds=490)   # the session called again after 490 of the ~500 seconds owed
    second = await browser_mcp.browser_heartbeat(door)
    assert len(slept) == 2 and 0.0 < slept[1] < 11.0, "the rest of the pace, no more"
    assert second["wait_ms"] == 0 and second["next"] == "Load the page now."
    assert await _group_next(row.domain) == reserved, "nothing was reserved twice"


async def test_a_next_item_wait_that_would_pass_the_hold_limit_is_handed_back_not_held(js, door, slept, monkeypatch):
    replies = iter([{"ok": True, "wait_seconds": 150}, {"ok": True, "wait_seconds": 150}, {"ok": True}])

    async def next_item(session, owner):
        return next(replies)

    monkeypatch.setattr(browser_mcp.browser_door, "next_item", next_item)
    reply = await browser_mcp.browser_next_item(door)
    assert slept == [150] and reply["wait_seconds"] == 150, "the second 150 would pass 240 in all: handed back"


# --- 3: one page digest at a time ------------------------------------------------------------------------------------


async def test_a_second_page_digest_while_one_runs_is_refused_at_once(js, door, monkeypatch):
    await _held(box=None, pace_at=None, at=datetime.now(UTC))
    started, release = asyncio.Event(), asyncio.Event()
    calls: list[str] = []

    async def digest(session, owner, url):
        calls.append(url)
        started.set()
        await release.wait()
        return {"ok": True}

    monkeypatch.setattr(browser_mcp.browser_code, "page_digest", digest)
    first = asyncio.create_task(browser_mcp.browser_page_digest(door, f"https://www.{DOMAIN}/jobs/1"))
    await started.wait()
    second = await browser_mcp.browser_page_digest(door, f"https://www.{DOMAIN}/jobs/2")
    assert second["ok"] is False and "one at a time" in second["how_to_fix"] and calls == [f"https://www.{DOMAIN}/jobs/1"]
    release.set()
    assert (await first)["ok"] is True
    again = await browser_mcp.browser_page_digest(door, f"https://www.{DOMAIN}/jobs/3")
    assert again["ok"] is True, "the next one goes once the first has answered"


# --- 4: a batch of any size ------------------------------------------------------------------------------------------


async def test_a_batch_over_the_slice_size_is_taken_in_slices_not_refused(js):
    await browser_world(extra_sites=False)
    cards = [browser_card(n) for n in range(1, 61)]
    reply = await scan_hand_in(cards, now=NOW)
    assert (reply["ok"], reply["handed"], reply["new"], reply["known"]) == (True, 60, 60, 0)
    async with db.session_factory()() as session:
        from app.jobsearch.models import JobPosting

        assert len((await session.scalars(select(JobPosting))).all()) == 60


async def test_a_bad_posting_in_a_late_slice_refuses_the_whole_big_batch_and_keeps_none(js):
    from app.jobsearch.browser import reader as br
    from app.jobsearch.models import JobPosting

    await browser_world(extra_sites=False)
    cards = [browser_card(n) for n in range(1, 61)]
    cards[55] = {**cards[55], "title": ""}
    with pytest.raises(br.BrowserError) as raised:
        await scan_hand_in(cards, now=NOW)
    assert "posting 56: title is required" in str(raised.value)
    async with db.session_factory()() as session:
        assert (await session.scalars(select(JobPosting))).all() == []


def test_the_returned_item_is_told_its_tab_is_already_closed_and_to_ask_for_the_next_item():
    assert "close what you opened" not in bd.RETURNED_NEXT.lower()
    assert "already closed" in bd.RETURNED_NEXT and "browser.next_item" in bd.RETURNED_NEXT
