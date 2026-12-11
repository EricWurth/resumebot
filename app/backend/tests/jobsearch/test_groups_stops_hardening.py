"""Night-path fixes found in the 2026-12-01 code review (fetch-pacing-04, -05, -07, -08): a refusal's stop is saved with
the same retries as a rest's and replayed when it could not be; a pace wait cut by the read's deadline sends nothing; a
429 back-off survives a restart; a request for another job system's host takes that system's lease. Made-up hosts and
job systems; no network, no real sleeps."""

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import select

from app import db
from app.errors import Busy
from app.jobsearch import adapters
from app.jobsearch.fetch import groups, host_stops, polite
from app.jobsearch.models import BrowserDomain
from app.sites import registry
from tests.support import DEFAULT_OWNER as OWNER

SYS_A, SYS_B = "system:sysa", "system:sysb"


@pytest.fixture
def systems(monkeypatch):
    boards = {"sysa.test": SimpleNamespace(key="sysa", kind="job_system", public_api=True),
              "sysb.test": SimpleNamespace(key="sysb", kind="job_system", public_api=False)}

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
    monkeypatch.setitem(adapters.ADAPTERS, "sysb", object())
    monkeypatch.setattr(groups, "ACTIVE", None)
    return boards


@pytest.fixture
def no_wait(monkeypatch):
    async def nap(_):
        return None

    monkeypatch.setattr(host_stops, "_pause", nap)
    monkeypatch.setattr(groups, "sleep", nap)


async def _row(key: str) -> BrowserDomain | None:
    async with db.session_factory()() as session:
        return await session.scalar(select(BrowserDomain).where(
            BrowserDomain.owner == OWNER, BrowserDomain.domain == key))


async def _loaded() -> None:
    async with db.session_factory()() as session:
        await host_stops.load(session, OWNER)


# --- fetch-pacing-04: a refusal's stop is saved with retries, and replayed when it could not be ---


async def test_a_refusal_save_that_meets_a_busy_write_turn_is_kept_on_the_next_try(js, no_wait, monkeypatch):
    real, calls = host_stops.stop, []

    async def busy_once(*args, **kwargs):
        calls.append(args[2])
        if len(calls) == 1:
            raise Busy("another call is writing")
        return await real(*args, **kwargs)

    monkeypatch.setattr(host_stops, "stop", busy_once)
    await _loaded()
    try:
        await host_stops.record_fetch_refusal("plain.example.test", 403)
        row = await _row("plain.example.test")
        assert row is not None and row.stopped_at is not None and row.refusals == 1
        assert len(calls) == 2
    finally:
        host_stops.reset()


async def test_a_refusal_whose_every_save_failed_is_replayed_once_the_turn_is_free(js, no_wait, monkeypatch):
    real, failing = host_stops.stop, [True]

    async def stop(*args, **kwargs):
        if failing[0]:
            raise Busy("another call is writing")
        return await real(*args, **kwargs)

    monkeypatch.setattr(host_stops, "stop", stop)
    await _loaded()
    try:
        await host_stops.record_fetch_refusal("plain.example.test", 403)
        assert await _row("plain.example.test") is None, "nothing could be saved yet"
        assert host_stops.stopped_reason("plain.example.test") is not None, "the host is stopped in memory meanwhile"
        failing[0] = False
        await _loaded()  # a restart's load replays what was never saved
        row = await _row("plain.example.test")
        assert row is not None and row.stopped_at is not None and row.refusals == 1
        assert host_stops.stopped_reason("plain.example.test") is not None
    finally:
        host_stops.reset()


async def test_a_stop_whose_replay_fails_inside_load_stays_stopped_in_memory(js, no_wait, monkeypatch):
    async def stop(*args, **kwargs):
        raise Busy("another call is writing")

    monkeypatch.setattr(host_stops, "stop", stop)
    await _loaded()
    try:
        await host_stops.record_fetch_refusal("plain.example.test", 403)
        before = host_stops.stop_ends("plain.example.test")
        assert before is not None
        await _loaded()  # the one replay fails again, and the load rebuilds from the data, which holds nothing
        assert host_stops.stopped_reason("plain.example.test") is not None, "the host must not be read again"
        assert host_stops.stop_ends("plain.example.test") == before
    finally:
        host_stops.reset()


async def test_a_refusal_waiting_to_be_saved_is_replayed_by_the_next_record(js, no_wait, monkeypatch):
    real, failing = host_stops.stop, [True]

    async def stop(*args, **kwargs):
        if failing[0]:
            raise Busy("another call is writing")
        return await real(*args, **kwargs)

    monkeypatch.setattr(host_stops, "stop", stop)
    await _loaded()
    try:
        await host_stops.record_fetch_refusal("plain.example.test", 403)
        failing[0] = False
        await host_stops.record_fetch_refusal("other.example.test", 403)
        for host in ("plain.example.test", "other.example.test"):
            row = await _row(host)
            assert row is not None and row.stopped_at is not None, host
    finally:
        host_stops.reset()


# --- fetch-pacing-05: a pace wait the deadline cut sends nothing ---


async def test_a_pace_wait_cut_by_the_deadline_raises_and_the_request_is_not_sent(systems, monkeypatch, no_wait):
    sent = []

    def handle(request: httpx.Request) -> httpx.Response:
        sent.append(request.url.path)
        return httpx.Response(404) if request.url.path == "/robots.txt" else httpx.Response(200, text="ok")

    fetch = polite.Fetcher(httpx.AsyncClient(transport=httpx.MockTransport(handle)), per_host_seconds=0.0)
    night = groups.Night("n", window_seconds=20_000.0)
    night.pacer(SYS_A).left = 10  # a long window: the gap to the next request is planned in hours
    monkeypatch.setattr(groups, "ACTIVE", night)
    await fetch.get("https://acme.sysa.test/one")
    before = [p for p in sent if p != "/robots.txt"]
    fetch.deadline = groups.now() + 5.0
    with pytest.raises(polite.TurnLate):
        await fetch.get("https://acme.sysa.test/two")
    assert [p for p in sent if p != "/robots.txt"] == before, "a read out of time asks nothing"


async def test_a_pace_wait_that_fits_the_deadline_still_goes_on(systems, monkeypatch, no_wait):
    night = groups.Night("n", window_seconds=100.0)
    night.pacer(SYS_A).left = 2
    monkeypatch.setattr(groups, "ACTIVE", night)
    await groups.pace_wait("acme.sysa.test", 1.0)
    await groups.pace_wait("acme.sysa.test", 1.0, deadline=groups.now() + 10_000.0)  # no TurnTimeUp


# --- fetch-pacing-07: a 429's back-off outlives a restart ---


async def test_a_429_back_off_is_kept_for_a_fresh_process_within_the_last_pace(js, systems, monkeypatch):
    monkeypatch.setattr(groups, "_NIGHTS", {})
    monkeypatch.setattr(groups, "_DEFAULT", {})
    assert groups.slow_down("acme.sysb.test", 2.0, 60.0) == groups.OWN_BACKEND_FLOOR * 2
    await asyncio.gather(*list(groups._SAVES))  # the save the back-off made
    # a fresh process: nothing in memory
    monkeypatch.setattr(groups, "_NIGHTS", {})
    monkeypatch.setattr(groups, "_DEFAULT", {})
    async with db.session_factory()() as session:
        night = await groups.begin(session, OWNER, datetime.now(UTC), ["system:sysb"])
    try:
        pacer = night.pacer(SYS_B)
        assert pacer.floor > groups.OWN_BACKEND_FLOOR, "the doubled floor was forgotten with the process"
        assert pacer.floor <= groups.OWN_BACKEND_FLOOR * 2 + 1
    finally:
        groups.ACTIVE = None


async def test_a_back_off_long_past_is_forgotten_by_a_fresh_process(js, systems, monkeypatch):
    monkeypatch.setattr(groups, "_NIGHTS", {})
    async with db.session_factory()() as session:
        row = await groups.group_row(session, OWNER, SYS_B)
        row.next_page_at = datetime.now(UTC) - timedelta(hours=1)
        await session.commit()
    async with db.session_factory()() as session:
        night = await groups.begin(session, OWNER, datetime.now(UTC), ["system:sysb"])
    try:
        assert night.pacer(SYS_B).floor == groups.OWN_BACKEND_FLOOR
    finally:
        groups.ACTIVE = None


# --- fetch-pacing-08: a request for another job system's host takes that system's lease ---


class _Holder:
    def __init__(self, group: str, site: str, kind: str = groups.TURN) -> None:
        self.release, self.held = asyncio.Event(), asyncio.Event()
        self.task = asyncio.ensure_future(self._run(group, site, kind))

    async def _run(self, group, site, kind):
        async with groups.site_turn(group, site, kind):
            self.held.set()
            await self.release.wait()


async def test_a_task_holding_one_systems_lease_waits_for_the_holder_of_anothers_for_a_request(systems):
    other = _Holder(SYS_B, "b-board")
    await other.held.wait()
    got = asyncio.Event()

    async def reads():
        async with groups.site_turn(SYS_A, "a-board", groups.TURN):
            async with groups.site_turn(SYS_B, "b-host", groups.SINGLE):
                got.set()

    task = asyncio.ensure_future(reads())
    for _ in range(10):
        await asyncio.sleep(0)
    assert not got.is_set(), "two sites of one job system were asked at once"
    other.release.set()
    await asyncio.wait_for(task, 30)
    assert got.is_set()
    await other.task


async def test_two_groups_held_in_opposite_orders_do_not_deadlock(systems):
    a_holds, b_holds = asyncio.Event(), asyncio.Event()
    outcome: dict[str, str] = {}

    async def one():  # holds A, then asks for a request of B
        async with groups.site_turn(SYS_A, "a1", groups.BATCH):
            a_holds.set()
            await b_holds.wait()
            async with groups.site_turn(SYS_B, "b-host", groups.SINGLE):
                outcome["one"] = "read"

    async def two():  # holds B, then asks for a request of A
        async with groups.site_turn(SYS_B, "b1", groups.BATCH):
            b_holds.set()
            await a_holds.wait()
            await asyncio.sleep(0)
            try:
                async with groups.site_turn(SYS_A, "a-host", groups.SINGLE):
                    outcome["two"] = "read"
            except groups.TurnTimeUp:
                outcome["two"] = "late"

    await asyncio.wait_for(asyncio.gather(one(), two()), 5)
    assert outcome["one"] == "read" and outcome["two"] == "late"


async def test_a_request_inside_its_own_groups_lease_takes_no_second_one(systems):
    async with groups.site_turn(SYS_A, "a1", groups.BATCH):
        async with groups.site_turn(SYS_A, "a-host", groups.SINGLE, deadline=groups.now()):
            pass
