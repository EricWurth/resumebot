"""The `refusals` figure (g13, docs/PRD.md path 50.5): refusals by path and kind, hosts newly stopped and lifted, reads
waiting behind a stop, boards left unread by robots.txt. Made-up `.test` hosts, an injected clock, no network."""

import uuid
from datetime import UTC, date, datetime, timedelta

import pytest

from app import db
from app.jobsearch import figures
from app.jobsearch.browser import pace as bp
from app.jobsearch.fetch import host_stops, robots_kept
from app.jobsearch.models import BrowserItem
from app.jobsearch.work import day_tally, hours
from tests.support import DEFAULT_OWNER as OWNER

NOW = datetime(2026, 12, 2, 15, 0, tzinfo=UTC)
DAY = hours.day_of(NOW)
START, END = hours.day_start(DAY), hours.day_start(DAY) + timedelta(days=1)


@pytest.fixture(autouse=True)
def _world(js, monkeypatch):
    day_tally.reset()
    host_stops.reset()
    host_stops._stopped = {}  # the stops are loaded
    monkeypatch.setattr(host_stops, "utc_now", lambda: NOW)
    monkeypatch.setattr("app.jobsearch.figures.refusals.utc_now", lambda: NOW)
    yield
    day_tally.reset()
    host_stops.reset()


async def _door(day: date = DAY) -> dict | None:
    async with db.read_session_factory()() as session:
        got = await figures.SECTIONS["refusals"](session, OWNER, day, START, END)
    return None if got is None else got.door


async def test_a_day_that_recorded_nothing_says_nothing():
    assert await _door() is None


async def test_a_403_on_a_plain_read_and_a_bot_check_add_the_counts():
    await host_stops.record_fetch_refusal("https://a.example.test/jobs", 403, path="plain")
    await host_stops.record_fetch_refusal("https://b.example.test/jobs", 403, "check", via="camoufox")
    door = await _door()
    assert door["refusals"] == {"plain": {"403": 1}, "page": {"bot_check": 1}}


async def test_a_429_rest_counts_one_soft_limit():
    await host_stops.record_fetch_rest("c.example.test", "answered 429 again")
    assert (await _door())["refusals"] == {"plain": {"soft_limit": 1}}


async def test_a_stop_then_a_lift_moves_the_host_from_stopped_to_lifted():
    await host_stops.record_fetch_refusal("https://d.example.test/x", 403, path="plain")
    await host_stops.record_fetch_refusal("https://e.example.test/x", 403, path="plain")
    assert (await _door())["stopped_new"] == ["d.example.test", "e.example.test"]
    async with db.session_factory()() as session:
        await host_stops.lift(session, OWNER, "d.example.test")
        await session.commit()
    door = await _door()
    assert door["stopped_new"] == ["e.example.test"] and door["lifted"] == ["d.example.test"]


async def test_a_dry_run_lift_records_nothing():
    await host_stops.record_fetch_refusal("https://d.example.test/x", 403, path="plain")
    async with db.session_factory()() as session:
        await host_stops.lift(session, OWNER, "d.example.test", dry_run=True)
    assert (await _door())["lifted"] == []


async def _item(link: str, domain: str, target: str) -> None:
    async with db.session_factory()() as session:
        session.add(BrowserItem(id=uuid.uuid4(), owner=OWNER, kind="read", target=target, link=link, domain=domain,
                                state=bp.WAITING, next_at=NOW))
        await session.commit()


async def test_waiting_reads_are_counted_only_for_hosts_in_force():
    await _item("https://held.example.test/p/1", "held.example.test", "1")
    await _item("https://held.example.test/p/2", "held.example.test", "2")
    await _item("https://free.example.test/p/3", "free.example.test", "3")
    assert await _door() is None, "nothing is stopped, so nothing waits behind a stop"
    await host_stops.record_fetch_refusal("https://held.example.test/p/0", 403, path="plain")
    door = await _door()
    assert door["waiting_reads"] == 2 and door["waiting_by_group"] == {"held.example.test": 2}


async def test_a_polite_read_refused_by_robots_adds_the_robots_count():
    robots_kept.left_unread("f.example.test", NOW)
    door = await _door()
    assert door["robots_unread"] == 1 and door["refusals"] == {"plain": {"robots": 1}}


async def test_a_page_browser_refusal_adds_no_robots_count():
    # a page-browser read never consults robots.txt, so only the fetcher's refusal reaches robots_kept.left_unread
    await host_stops.record_fetch_refusal("https://g.example.test/x", 403, "check", via="camoufox")
    door = await _door()
    assert door["robots_unread"] == 0 and "robots" not in door["refusals"]["page"]


def test_polite_books_robots_only_where_it_refuses_a_plain_read():
    import inspect

    from app.jobsearch.browser import code, reader
    from app.jobsearch.fetch import polite

    assert "robots_kept.left_unread" in inspect.getsource(polite.Fetcher._page)
    for module in (code, reader):
        assert "left_unread" not in inspect.getsource(module), "the page browser never consults robots.txt"
