"""The code workers lose no time to a pace that is far off, and take a ready site while another waits (2.46.0).

A worker whose item's domain is not due for longer than the try's wall leaves holds the item to then instead of
sleeping on it (`items.PaceAhead`, `code_hold`); a group some task holds the lease of is offered to no taker; an idle
worker sleeps until the earliest item is ready; code-worker tabs count toward the visit's cap and the memory gate; one
log line says where a settled item's seconds went. Every name here is made up and no test reaches a browser or the
network."""

import logging
import random
import uuid
from datetime import datetime, timedelta

import pytest

from app import db
from app.jobsearch.browser import code as browser_code
from app.jobsearch.browser import items as bd
from app.jobsearch.browser import pace as bp
from app.jobsearch.browser import queue as bq
from app.jobsearch.browser import takeable
from app.jobsearch.browser.recipes import visit
from app.jobsearch.fetch import groups, host_stops
from app.jobsearch.models import BrowserAttempt, BrowserItem
from app.timeutil import aware
from tests.builders import browser_world, items
from tests.jobsearch.example_world import example_world  # noqa: F401  (the fixture)
from tests.jobsearch.test_browser_code import CAREERS, NOW, _sourced, no_browser  # noqa: F401  (the fixture)
from tests.support import DEFAULT_OWNER as OWNER

pytestmark = pytest.mark.usefixtures(
    "the_queue_is_made_before_a_hand_out", "map_window_open", "example_world", "no_browser")

CODE = "code-test0001"
LATER = NOW + timedelta(hours=1)


async def _group_waits_until(domain: str, at: datetime) -> None:
    async with db.session_factory()() as session:
        (await bp.group_pace(session, OWNER, domain)).next_page_at = at
        await session.commit()


async def _attempts() -> list[str]:
    async with db.session_factory()() as session:
        from sqlalchemy import select

        return list((await session.scalars(select(BrowserAttempt.note))).all())


async def _held_item(monkeypatch) -> BrowserItem:
    """One read item whose try asks for a page turn while its group's next page is an hour off."""
    await browser_world(extra_sites=False)
    await _sourced(1)

    async def read(job, hosts, turn):
        await _group_waits_until(job.domain, LATER)
        await turn()
        raise AssertionError("the turn should have been refused")

    monkeypatch.setattr(browser_code, "read_by_code", read)
    assert await browser_code.code_once(OWNER, CODE, NOW) is True
    return (await items(kind="read"))[0]


async def test_a_pace_further_off_than_the_wall_holds_the_item_to_then_with_nothing_used(js, monkeypatch):
    row = await _held_item(monkeypatch)
    assert (row.state, row.tries, row.last_result, row.leased_by) == ("waiting", 0, None, None)
    assert aware(row.next_at) == LATER
    assert await _attempts() == [], "no attempt row"
    async with db.session_factory()() as session:
        own = await bp._pace(session, OWNER, row.domain)
        group = await bp.group_pace(session, OWNER, row.domain)
        assert aware(own.next_page_at) >= LATER and aware(group.next_page_at) >= LATER, "domain and group both held"
        assert not own.blocks, "no refusal was counted"


async def test_a_held_item_is_offered_to_no_one_before_its_time_and_to_the_code_after_it(js, monkeypatch):
    row = await _held_item(monkeypatch)
    async with db.session_factory()() as session:
        before = [r.id for r, at in await takeable.ask(session, takeable.Taker.code(OWNER), NOW + timedelta(minutes=5))
                  if at <= NOW + timedelta(minutes=5)]
        after = [r.id for r, at in await takeable.ask(session, takeable.Taker.code(OWNER), LATER + timedelta(minutes=1))
                 if at <= LATER + timedelta(minutes=1)]
    assert before == [] and after == [row.id]


async def test_a_held_item_is_not_takeable_outside_a_ticked_hour(js, monkeypatch):
    row = await _held_item(monkeypatch)
    from app.jobsearch.work import hours as night

    monkeypatch.setattr(night, "in_ticked", lambda s, mission, now=None: False)
    async with db.session_factory()() as session:
        ready = [r.id for r, at in await takeable.ask(session, takeable.Taker.code(OWNER), LATER + timedelta(hours=2))
                 if at <= LATER + timedelta(hours=2)]
    assert row.id not in ready


async def test_the_end_of_a_rest_later_than_the_pace_is_where_the_item_is_held_to(js, monkeypatch):
    await browser_world(extra_sites=False)
    await _group_waits_until("alpha.test", LATER)
    ends = NOW + timedelta(hours=5)
    monkeypatch.setattr(host_stops, "stop_ends", lambda host, now=None: ends)
    async with db.session_factory()() as session:
        with pytest.raises(bd.PaceAhead) as ahead:
            await bd.page_turn(session, OWNER, "alpha.test", NOW, wall_left=60.0)
        assert ahead.value.until == ends
        assert aware((await bp.group_pace(session, OWNER, "alpha.test")).next_page_at) == LATER, "nothing reserved"


async def test_a_pace_the_wall_can_wait_out_is_reserved_and_slept_as_before(js, monkeypatch):
    await browser_world(extra_sites=False)
    soon = NOW + timedelta(seconds=30)
    await _group_waits_until("alpha.test", soon)
    monkeypatch.setattr(bp, "natural_gap", lambda pace, domain, rng=None: timedelta(seconds=45))
    async with db.session_factory()() as session:
        assert await bd.page_turn(session, OWNER, "alpha.test", NOW, wall_left=300.0) == 30.0
        assert aware((await bp.group_pace(session, OWNER, "alpha.test")).next_page_at) == soon + timedelta(seconds=45)


@pytest.mark.parametrize("kind", [groups.TURN, groups.BATCH, groups.SINGLE])
async def test_a_group_some_task_holds_is_offered_to_no_taker_while_another_group_is(js, kind):
    await browser_world(extra_sites=False)
    async with db.session_factory()() as session:
        for key, domain in (("held", "alpha.test"), ("free", "beta.test")):
            session.add(BrowserItem(
                id=uuid.uuid5(uuid.NAMESPACE_URL, key), owner=OWNER, kind=bp.READ, target=key,
                link=f"https://www.{domain}/jobs/{key}", domain=domain, state="waiting", tries=0, next_at=NOW,
                priority=0, order_at=NOW, code_at=None, code_only=True, created_at=NOW))
        await session.commit()
    async with groups.site_turn(groups.group_of_host("alpha.test"), "alpha.test", kind):
        async with db.session_factory()() as session:
            code = [r.target for r, _ in await takeable.ask(session, takeable.Taker.code(OWNER), NOW)]
            asked = [r.target for r, _ in await takeable.ask(session, takeable.Taker.session(OWNER, bp.WORKER), NOW)]
    assert "held" not in code and "held" not in asked
    assert "free" in code


async def test_two_sites_of_one_group_are_never_offered_together_to_three_workers(js):
    await browser_world(extra_sites=False)
    async with db.session_factory()() as session:
        for key in ("one", "two"):
            session.add(BrowserItem(
                id=uuid.uuid5(uuid.NAMESPACE_URL, key), owner=OWNER, kind=bp.READ, target=key,
                link=f"https://www.alpha.test/jobs/{key}", domain="alpha.test", state="waiting", tries=0,
                next_at=NOW, priority=0, order_at=NOW, code_at=None, code_only=True, created_at=NOW))
        await session.commit()
    async with groups.site_turn(groups.group_of_host("alpha.test"), "alpha.test", groups.SINGLE):
        async with db.session_factory()() as session:
            for _ in range(browser_code.CODE_WORKERS):
                assert await takeable.ask(session, takeable.Taker.code(OWNER), NOW) == []


def test_an_idle_worker_sleeps_until_the_earliest_item_is_ready_clamped_with_a_little_jitter():
    rng = random.Random(7)
    near = browser_code.idle_sleep(NOW + timedelta(seconds=1), NOW, rng)
    far = browser_code.idle_sleep(NOW + timedelta(hours=1), NOW, rng)
    mid = browser_code.idle_sleep(NOW + timedelta(seconds=30), NOW, rng)
    past = browser_code.idle_sleep(NOW - timedelta(seconds=30), NOW, rng)
    assert 5.0 <= near <= 8.0 and 60.0 <= far <= 63.0 and 30.0 <= mid <= 33.0 and 5.0 <= past <= 8.0


def test_an_idle_worker_with_nothing_queued_has_no_wake_time():
    assert browser_code.idle_sleep(None, NOW) is None


async def test_code_take_says_when_the_earliest_waiting_item_is_ready(js):
    await browser_world(extra_sites=False)
    await _sourced(1)
    later = NOW + timedelta(seconds=10)  # within `WAIT_UP_TO`, what a taker is told of
    async with db.session_factory()() as session:
        await bq.refresh(session, OWNER, NOW)
        await session.commit()
    await _group_waits_until((await items(kind="read"))[0].domain, later)
    async with db.session_factory()() as session:
        assert await bd.code_take(session, OWNER, CODE, NOW) is None
        await session.commit()
    assert aware(bd.code_due(CODE)) == later
    assert bd.code_due(CODE) is None, "said once"


async def test_a_code_take_with_nothing_queued_leaves_no_due_time(js):
    await browser_world(extra_sites=False)
    async with db.session_factory()() as session:
        assert await bd.code_take(session, OWNER, CODE, NOW) is None
        await session.commit()
    assert bd.code_due(CODE) is None


async def test_a_code_workers_open_tab_counts_toward_the_visits_cap(monkeypatch):
    monkeypatch.setattr(browser_code, "_code_tabs", visit.MAX_OPEN)
    opened: list = []
    async def known(_ids):
        return set()

    batch = visit.Visit(title_words=frozenset(), known_text=known)
    await batch._open(object(), object(), object(), [{"href": "https://x.test/1"}],
                      visit.VisitRun(None, (), None, lambda: False), opened)
    assert opened == [] and batch.off, "no tab was opened and the visit says why"


async def test_the_page_load_takes_no_new_tab_while_the_memory_is_short_and_the_item_waits(js, monkeypatch):
    monkeypatch.setattr(visit, "_measure", lambda driver: (visit.BROWSER_MEMORY_MAX + 1, 8 * 1024 ** 3))
    monkeypatch.setattr(browser_code, "_memory_look", (-1e9, None))

    class Shared:
        driver = object()

    from app.jobsearch.browser import camoufox

    monkeypatch.setattr(camoufox, "shared", lambda: Shared())
    with pytest.raises(browser_code.MemoryHeld):
        await browser_code._room_for_a_tab()
    monkeypatch.setattr(visit, "_measure", lambda driver: (1024 ** 3, visit.FREE_MEMORY_MIN - 1))
    monkeypatch.setattr(browser_code, "_memory_look", (-1e9, None))
    with pytest.raises(browser_code.MemoryHeld):
        await browser_code._room_for_a_tab()
    monkeypatch.setattr(visit, "_measure", lambda driver: (1024 ** 3, 8 * 1024 ** 3))
    monkeypatch.setattr(browser_code, "_memory_look", (-1e9, None))
    await browser_code._room_for_a_tab()


async def test_a_settled_item_logs_its_group_path_and_where_its_seconds_went_and_no_page_text(
        js, monkeypatch, caplog):
    await browser_world(extra_sites=False)
    await _sourced(1)
    link = CAREERS.format(n=1)

    async def read(job, hosts, turn):
        timing = browser_code._timing.get()
        timing.pace_wait, timing.lock_wait, timing.paged = 12.0, 3.0, True
        return {"result": bp.GONE, "url": link, "note": "The listing says: closed"}

    monkeypatch.setattr(browser_code, "read_by_code", read)
    with caplog.at_level(logging.INFO, logger=browser_code.log.name):
        assert await browser_code.code_once(OWNER, CODE, NOW) is True
    line = next(r.getMessage() for r in caplog.records if "settled:" in r.getMessage())
    assert "group=northwind1.test" in line and "path=code" in line
    assert "pace_wait=12.0" in line and "lock_wait=3.0" in line and "read=" in line
    assert "closed" not in line


def test_the_settled_line_says_plain_when_no_page_was_opened():
    line = browser_code.settled_line("x", "alpha.test", browser_code.Timing())
    assert "path=plain" in line and "group=alpha.test" in line


def test_three_code_workers_run():
    assert browser_code.CODE_WORKERS == 3
