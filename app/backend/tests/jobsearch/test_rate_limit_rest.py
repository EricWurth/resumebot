"""A rate limit (429, a soft limit) rests a job system to the owner's next off hours and never stops it for good
(docs/PRD.md 28.5a; the owner, 2026-11-22: "one block doesn't shut down the whole app"). A 403 is a refusal and is
scoped to its own board; a 5xx records nothing. Made-up hosts and job systems; no network."""

import logging
from datetime import UTC, datetime
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import select

from app import db
from app.jobsearch import adapters
from app.jobsearch.fetch import host_stops, polite
from app.jobsearch.models import BrowserDomain
from app.sites import registry
from tests.support import DEFAULT_OWNER as OWNER


@pytest.fixture
def system(monkeypatch):
    boards = {"sysa.example.test": SimpleNamespace(key="sysa", name="Sysa Jobs", kind="job_system", public_api=True)}

    def for_host(host):
        host = (host or "").lower()
        return next((r for d, r in boards.items() if host == d or host.endswith("." + d)), None)

    monkeypatch.setattr(registry, "for_host", for_host)
    real = registry.current()

    class Stand:
        runbooks = list(boards.values())

        def __getattr__(self, name):
            return getattr(real, name)

    monkeypatch.setattr(registry, "current", Stand)
    monkeypatch.setitem(adapters.ADAPTERS, "sysa", object())


def _fetcher(handle) -> polite.Fetcher:
    """The site's answers are the test's, except that it has no robots.txt: an answer that is not a file or no file (a
    429 or a 403 for it too) is no word that everything is allowed, and nothing is read (the owner, 2026-11-27)."""
    def answer(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404) if request.url.path == "/robots.txt" else handle(request)

    return polite.Fetcher(httpx.AsyncClient(transport=httpx.MockTransport(answer)), per_host_seconds=0)


async def _row(key: str) -> BrowserDomain | None:
    async with db.session_factory()() as session:
        return await session.scalar(select(BrowserDomain).where(
            BrowserDomain.owner == OWNER, BrowserDomain.domain == key))


async def _loaded() -> None:
    async with db.session_factory()() as session:
        await host_stops.load(session, OWNER)


def _answer(status: int):
    return lambda request: httpx.Response(status, headers={"Retry-After": "0"})


async def test_a_double_429_rests_the_tenant_and_the_system_to_the_next_off_hours_toward_no_stop_for_good(js, system):
    await _loaded()
    try:
        with pytest.raises(polite.Rested):
            await _fetcher(_answer(429)).get("https://acme.sysa.example.test/jobs")
        for key in ("acme.sysa.example.test", "system:sysa"):
            row = await _row(key)
            assert row is not None and row.stopped_until is not None and row.refusals == 0
    finally:
        host_stops.reset()


async def test_ten_rests_in_a_row_never_make_a_stop_for_good(js, system):
    now = datetime.now(UTC)
    for _ in range(10):
        async with db.session_factory()() as session:
            row = await host_stops.stop(session, OWNER, "system:sysa", now, "x, rested until the next off hours",
                                        rest=True)
            assert row.stopped_until is not None and row.refusals == 0
            await session.commit()
        host_stops.reset()
        await _loaded()
        now = (await _row("system:sysa")).stopped_until  # the night after: the rest has ended
        assert now is not None
    host_stops.reset()


async def test_a_rest_after_a_first_refusal_stays_a_rest_and_adds_no_count(js, system):
    now = datetime.now(UTC)
    async with db.session_factory()() as session:
        await host_stops.stop(session, OWNER, "plain.example.test", now, "answered 403")
        await session.commit()
    later = (await _row("plain.example.test")).stopped_until
    async with db.session_factory()() as session:
        row = await host_stops.stop(session, OWNER, "plain.example.test", later, "x", rest=True)
        assert row.stopped_until is not None and row.refusals == 1
    host_stops.reset()


async def test_a_second_429_on_a_host_whose_system_already_rests_saves_cleanly_and_both_rows_exist(js, system, caplog):
    await _loaded()
    try:
        with pytest.raises(polite.Rested):
            await _fetcher(_answer(429)).get("https://acme.sysa.example.test/jobs")
        host_stops.reset()
        await _loaded()
        async with db.session_factory()() as session:  # the tenant's own row ends, the system's rest stays
            tenant = await session.scalar(select(BrowserDomain).where(
                BrowserDomain.owner == OWNER, BrowserDomain.domain == "acme.sysa.example.test"))
            tenant.stopped_at = tenant.stopped_for = tenant.stopped_until = None
            await session.commit()
        host_stops.reset()
        await _loaded()
        caplog.clear()
        with caplog.at_level(logging.ERROR):
            await host_stops.record_fetch_rest("acme.sysa.example.test", "x, rested until the next off hours")
            await host_stops.record_fetch_rest("beta.sysa.example.test", "x, rested until the next off hours")
        assert not [r for r in caplog.records if "could not keep the rest" in r.getMessage()]
        for key in ("acme.sysa.example.test", "beta.sysa.example.test", "system:sysa"):
            row = await _row(key)
            assert row is not None and row.stopped_until is not None
    finally:
        host_stops.reset()


async def test_a_rested_systems_waiting_items_are_not_ended_by_end_waiting(js, system):
    from app.jobsearch.browser import pace as browser_pace
    from app.jobsearch.models import BrowserItem

    now = datetime.now(UTC)
    async with db.session_factory()() as session:
        await host_stops.stop(session, OWNER, "system:sysa", now, "x, rested until the next off hours", rest=True)
        item = BrowserItem(owner=OWNER, kind="listing", target="x", next_at=now, domain="acme.sysa.example.test", link="https://acme.sysa.example.test/j/1",
                           state=browser_pace.WAITING)
        session.add(item)
        await session.flush()
        assert await host_stops.end_waiting(session, OWNER, now) == 0
        await session.refresh(item)
        assert item.state == browser_pace.WAITING and not item.last_note
        await session.rollback()


async def test_a_403_on_a_tenant_does_not_rest_the_system_group(js, system):
    await _loaded()
    try:
        with pytest.raises(polite.Refused):
            await _fetcher(_answer(403)).get("https://acme.sysa.example.test/jobs")
        assert await _row("system:sysa") is None
        assert host_stops.stopped_reason("beta.sysa.example.test") is None
    finally:
        host_stops.reset()


async def test_a_5xx_records_nothing(js, system):
    await _loaded()
    try:
        def handle(request):
            return httpx.Response(404 if request.url.path == "/robots.txt" else 503)

        reply = await _fetcher(handle).get("https://acme.sysa.example.test/jobs")
        assert reply.status_code == 503
        assert await _row("system:sysa") is None and await _row("acme.sysa.example.test") is None
    finally:
        host_stops.reset()


async def test_two_reads_that_rest_the_same_host_at_once_save_both_keys_once_with_no_error(js, system, caplog):
    import asyncio

    await _loaded()
    try:
        with caplog.at_level(logging.ERROR):
            await asyncio.gather(*[host_stops.record_fetch_rest(
                "acme.sysa.example.test", "x, rested until the next off hours") for _ in range(4)])
        assert not [r for r in caplog.records if "could not keep the rest" in r.getMessage()]
        for key in ("acme.sysa.example.test", "system:sysa"):
            row = await _row(key)
            assert row is not None and row.stopped_until is not None
    finally:
        host_stops.reset()


async def test_a_rest_save_that_meets_a_busy_write_turn_is_kept_on_the_next_try(js, system, monkeypatch, caplog):
    """Found live: 'could not keep the rest of system:...' (`Busy`: another call was writing) left the rest in memory
    only, for a day, and nothing in the record."""
    from app.errors import Busy

    async def no_wait(seconds):
        return None

    monkeypatch.setattr(host_stops, "_pause", no_wait)
    real, calls = host_stops.stop, []

    async def busy_twice(*args, **kwargs):
        calls.append(args[2])
        if len(calls) <= 2:
            raise Busy("another call is writing")
        return await real(*args, **kwargs)

    monkeypatch.setattr(host_stops, "stop", busy_twice)
    await _loaded()
    try:
        with caplog.at_level(logging.ERROR):
            await host_stops.record_fetch_rest("acme.sysa.example.test", "x, rested until the next off hours")
        assert not [r for r in caplog.records if "could not keep the rest" in r.getMessage()]
        row = await _row("system:sysa")
        assert row is not None and row.stopped_until is not None
    finally:
        host_stops.reset()


async def test_a_429_rest_note_and_log_carry_the_retry_after_as_received_and_the_exit(js, system, monkeypatch, caplog):
    monkeypatch.setattr(polite.egress, "exit_name", lambda: "XX")
    await _loaded()
    try:
        with caplog.at_level(logging.WARNING), pytest.raises(polite.Rested):
            await _fetcher(_answer(429)).get("https://acme.sysa.example.test/jobs")
        note = (await _row("system:sysa")).stopped_for
        assert "Retry-After: 0; exit: XX" in note
        # the one night line of the refusal (2.48.0) carries what the fetcher's own warning said: the wait and the exit
        assert any(r.getMessage().startswith("refusal ") and "retry_after=0" in r.getMessage()
                   and "exit=XX" in r.getMessage() for r in caplog.records)
    finally:
        host_stops.reset()


async def test_a_403_refusal_note_says_retry_after_none_and_the_exit(js, system, monkeypatch):
    monkeypatch.setattr(polite.egress, "exit_name", lambda: "XX")
    await _loaded()
    try:
        with pytest.raises(polite.Refused):
            await _fetcher(lambda request: httpx.Response(403)).get("https://acme.sysa.example.test/jobs")
        note = (await _row("acme.sysa.example.test")).stopped_for
        assert note.endswith("answered 403 (Retry-After: none; exit: XX)")
    finally:
        host_stops.reset()


def test_the_exit_is_named_by_country_tunnel_or_direct_and_never_a_key(monkeypatch):
    from app import egress
    monkeypatch.setattr(egress, "_verdict", None)
    monkeypatch.setattr(egress.settings, "egress_proxy", "")
    assert egress.exit_name() == "direct"
    monkeypatch.setattr(egress.settings, "egress_proxy", "http://127.0.0.1:1")
    assert egress.exit_name() == "tunnel"
    monkeypatch.setattr(egress, "_verdict", egress.Verdict(0.0, "cfg", "DE", None))
    assert egress.exit_name() == "DE"
