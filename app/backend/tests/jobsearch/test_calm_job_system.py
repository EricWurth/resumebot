"""A calm job system (docs/PRD.md 28.5b, the owner, 2026-11-29: "make the improvements to the API process you think will
help"): one request in flight across every tenant host, a start late in the night and spread over it, no retry after a
refusal, and the whole system rested when three different boards are refused in a row. Made-up hosts and job systems;
no network, the clock and the sleep replaced."""

import asyncio
import random
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import select

from app import db
from app.jobsearch import adapters
from app.jobsearch.fetch import groups, host_stops, polite
from app.jobsearch.models import BrowserDomain
from app.sites import registry
from tests.support import DEFAULT_OWNER as OWNER

REAL_SLEEP = asyncio.sleep


@pytest.fixture
def systems(monkeypatch):
    """`calm.test` (a job system whose reader asks to be read calmly) and `plain.test` (one that does not)."""
    boards = {"calm.test": SimpleNamespace(key="calm", name="Calm Jobs", kind="job_system", public_api=True),
              "plain.test": SimpleNamespace(key="plain", name="Plain Jobs", kind="job_system", public_api=True)}

    def for_host(host):
        host = (host or "").lower()
        return next((r for d, r in boards.items() if host == d or host.endswith("." + d)), None)

    monkeypatch.setattr(registry, "for_host", for_host)
    real = registry.current()

    class Stand:  # the real registry, with the made-up runbooks
        runbooks = list(boards.values())

        def __getattr__(self, name):
            return getattr(real, name)

    monkeypatch.setattr(registry, "current", Stand)
    monkeypatch.setitem(adapters.ADAPTERS, "calm", SimpleNamespace(calm=True))
    monkeypatch.setitem(adapters.ADAPTERS, "plain", object())
    groups._REFUSED_BOARDS.clear()
    yield
    groups._REFUSED_BOARDS.clear()


@pytest.fixture
def slept(monkeypatch):
    """The fetcher's and the pacer's sleeps replaced by a clock they move: what was waited, at no cost."""
    clock, seconds = [1000.0], []

    async def sleep(wait, *args):
        seconds.append(wait)
        clock[0] += wait

    monkeypatch.setattr(polite.asyncio, "sleep", sleep)
    monkeypatch.setattr(groups, "sleep", sleep)
    monkeypatch.setattr(groups, "now", lambda: clock[0])
    return seconds


def _fetcher(handle) -> polite.Fetcher:
    def answer(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404) if request.url.path == "/robots.txt" else handle(request)

    return polite.Fetcher(httpx.AsyncClient(transport=httpx.MockTransport(answer)), per_host_seconds=0)


async def _loaded() -> None:
    async with db.session_factory()() as session:
        await host_stops.load(session, OWNER)


async def _row(key: str):
    async with db.session_factory()() as session:
        return await session.scalar(select(BrowserDomain).where(
            BrowserDomain.owner == OWNER, BrowserDomain.domain == key))


# --- the group says so ---


def test_a_job_system_is_calm_when_its_reader_says_so(systems):
    assert groups.is_calm("system:calm") and not groups.is_calm("system:plain")
    assert not groups.is_calm("acme.example.test") and not groups.is_calm("system:unknown")


def test_every_host_of_a_calm_system_is_paced_as_one_site_and_any_other_host_as_itself(systems):
    assert polite.Fetcher._paced_as("acme.calm.test") == polite.Fetcher._paced_as("beta.calm.test") == "system:calm"
    assert polite.Fetcher._paced_as("acme.plain.test") == "acme.plain.test"
    assert polite.Fetcher._paced_as("plain-site.example.test") == "plain-site.example.test"


async def test_a_calm_systems_tenants_share_one_pace_clock_and_a_plain_systems_do_not(js, systems, slept):
    await _loaded()
    try:
        fetch = _fetcher(lambda r: httpx.Response(200))
        for host in ("acme.calm.test", "beta.calm.test", "acme.plain.test", "beta.plain.test"):
            await fetch.get(f"https://{host}/jobs")
        assert "system:calm" in fetch._last and not {"acme.calm.test", "beta.calm.test"} & set(fetch._last)
        assert {"acme.plain.test", "beta.plain.test"} <= set(fetch._last)
    finally:
        host_stops.reset()


# --- one request in flight across the tenants ---


async def _most_at_once(host_a: str, host_b: str) -> int:
    """Two readers, each inside a lease of the group already (the night's turn), asking two tenants at the same time:
    the most requests open together."""
    open_now, most = 0, 0

    async def handle(request: httpx.Request) -> httpx.Response:
        nonlocal open_now, most
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        open_now += 1
        most = max(most, open_now)
        await REAL_SLEEP(0.3)  # longer than the other tenant's first-visit robots.txt keeping takes
        open_now -= 1
        return httpx.Response(200)

    async def read(host):
        groups._HELD.set(frozenset({groups.group_of_host(host)}))  # a lease held: the request takes no lease
        fetch = polite.Fetcher(httpx.AsyncClient(transport=httpx.MockTransport(handle)), per_host_seconds=0)
        await fetch.get(f"https://{host}/jobs")

    await asyncio.gather(read(host_a), read(host_b))
    return most


@pytest.mark.parametrize(("hosts", "most"), [
    pytest.param(("acme.calm.test", "beta.calm.test"), 1,
                 id="one_request_is_in_flight_across_every_tenant_of_a_calm_system"),
    pytest.param(("acme.plain.test", "beta.plain.test"), 2,
                 id="two_tenants_of_a_system_that_is_not_calm_are_asked_at_once_as_before"),
])
async def test_a_calm_system_takes_one_request_at_a_time_and_another_takes_two(js, systems, slept, hosts, most):
    await _loaded()
    try:
        assert await _most_at_once(*hosts) == most
    finally:
        host_stops.reset()


# --- a start late in the night, spread over it ---


def test_a_calm_systems_first_read_is_at_a_random_point_in_the_first_part_of_the_night_never_in_its_first_minutes(
        systems):
    window = 6 * 3600.0
    low, high = (window * share for share in groups.CALM_START_SHARE)
    offsets = {groups.Night(f"night-{n}", window_seconds=window).offset("system:calm") for n in range(40)}
    assert len(offsets) > 20 and all(low <= o <= high for o in offsets)
    assert low > groups.START_WITHIN
    plain = [groups.Night(f"night-{n}", window_seconds=window).offset("system:plain") for n in range(40)]
    assert all(0.0 <= o <= groups.START_WITHIN for o in plain), "another job system keeps the ten-minute spread"
    assert (groups.Night("night-1", window_seconds=window).offset("system:calm")
            == groups.Night("night-1", window_seconds=window).offset("system:calm"))


def test_a_calm_system_read_only_in_the_page_browser_starts_in_the_first_ten_minutes_like_any_other(
        systems, monkeypatch):
    """The late start is the feed's (docs/PRD.md 28.5h). Found live on 2026-12-17: a job system read only in the page
    browser waited 53 minutes of a three-hour block, and 104 minutes of the next one after a restart."""
    monkeypatch.setitem(adapters.ADAPTERS, "calm", SimpleNamespace(calm=True, page_only=True))
    offsets = [groups.Night(f"night-{n}", window_seconds=6 * 3600.0).offset("system:calm") for n in range(40)]
    assert len(set(offsets)) > 20 and all(0.0 <= o <= groups.START_WITHIN for o in offsets)


async def test_a_calm_systems_first_request_of_the_night_waits_out_its_late_start(js, systems, slept, monkeypatch):
    night = groups.Night("night-7", window_seconds=6 * 3600.0, rng=random.Random(3))
    monkeypatch.setattr(groups, "ACTIVE", night)
    token = groups.nightly()
    try:
        await groups.pace_wait("acme.calm.test", 0.0)
        assert slept and slept[0] == pytest.approx(night.offset("system:calm"))
        assert slept[0] > groups.START_WITHIN
        slept.clear()
        await groups.pace_wait("acme.plain.test", 0.0)
        assert slept and slept[0] <= groups.START_WITHIN
    finally:
        groups._NIGHTLY.reset(token)


# --- no retry after a refusal; three boards in a row rest the system ---


async def test_a_429_from_a_calm_system_ends_the_board_with_no_retry_and_counts_as_a_refusal(js, systems, slept):
    await _loaded()
    asked: list[str] = []

    def handle(request):
        asked.append(request.url.host)
        return httpx.Response(429, headers={"Retry-After": "5"})

    try:
        with pytest.raises(polite.Refused) as raised:
            await _fetcher(handle).get("https://acme.calm.test/jobs")
        assert not isinstance(raised.value, polite.Rested)
        assert asked == ["acme.calm.test"], "asked once"
        assert polite.UNASKED_WAIT not in slept and 5.0 not in slept, "no wait for a retry"
        assert host_stops.stopped_reason("acme.calm.test"), "the board is paused: the first refusal"
        assert host_stops.stopped_reason("beta.calm.test") is None, "another board of the system is read"
    finally:
        host_stops.reset()


async def test_a_429_from_a_system_that_is_not_calm_is_still_asked_again_after_its_wait(js, systems, slept):
    await _loaded()
    asked: list[str] = []
    answers = iter([429, 200])

    def handle(request):
        asked.append(request.url.host)
        return httpx.Response(next(answers))

    try:
        assert (await _fetcher(handle).get("https://acme.plain.test/jobs")).status_code == 200
        assert asked == ["acme.plain.test"] * 2
    finally:
        host_stops.reset()


async def test_three_different_boards_refused_in_a_row_rest_the_whole_calm_system(js, systems, slept):
    await _loaded()
    try:
        fetch = _fetcher(lambda r: httpx.Response(429))
        for host in ("acme.calm.test", "beta.calm.test"):
            with pytest.raises(polite.Refused) as raised:
                await fetch.get(f"https://{host}/jobs")
            assert not isinstance(raised.value, polite.Rested)
        assert host_stops.stopped_reason("gamma.calm.test") is None
        with pytest.raises(polite.Rested):
            await _fetcher(lambda r: httpx.Response(429)).get("https://gamma.calm.test/jobs")
        assert host_stops.stopped_reason("delta.calm.test"), "every board of the system rests"
        group = await _row("system:calm")
        assert group is not None and group.stopped_until is not None and group.refusals == 0
    finally:
        host_stops.reset()


async def test_a_read_between_forgets_the_boards_refused_so_two_and_two_never_rest_the_system(js, systems, slept):
    await _loaded()
    try:
        bad, good = _fetcher(lambda r: httpx.Response(429)), _fetcher(lambda r: httpx.Response(200))
        for host in ("acme.calm.test", "beta.calm.test"):
            with pytest.raises(polite.Refused):
                await bad.get(f"https://{host}/jobs")
        await good.get("https://gamma.calm.test/jobs")
        for host in ("delta.calm.test", "epsilon.calm.test"):
            with pytest.raises(polite.Refused) as raised:
                await bad.get(f"https://{host}/jobs")
            assert not isinstance(raised.value, polite.Rested)
        assert host_stops.stopped_reason("zeta.calm.test") is None
    finally:
        host_stops.reset()


def test_the_same_board_refused_again_counts_once(systems):
    assert not groups.calm_refused("system:calm", "acme.calm.test")
    assert not groups.calm_refused("system:calm", "acme.calm.test")
    assert not groups.calm_refused("system:calm", "beta.calm.test")
    assert groups.calm_refused("system:calm", "gamma.calm.test")
    groups.calm_read("system:calm")
    assert not groups.calm_refused("system:calm", "delta.calm.test")
