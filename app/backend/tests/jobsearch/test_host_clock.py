"""Plain requests and page-browser tabs of one site take turns (audit browser-07, PRD 28.5b). The groups clock is
replaced, so no test sleeps; every host here is made up."""

import asyncio
import random

import pytest

from app.jobsearch.browser import pace
from app.jobsearch.fetch import groups, host_clock
from app.sites import added, registry


class Clock:
    def __init__(self):
        self.t = 1000.0
        self.slept = 0.0

    def now(self):
        return self.t

    async def sleep(self, seconds):
        self.t += seconds
        self.slept += seconds
        await asyncio.sleep(0)


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    c = Clock()
    monkeypatch.setattr(groups, "now", c.now)
    monkeypatch.setattr(groups, "sleep", c.sleep)
    monkeypatch.setattr(pace, "PAGE_GAP", (6.0, 6.0))
    host_clock.reset()
    yield c
    host_clock.reset()


async def plain(host, deadline=None):
    async with host_clock.turn(host, "plain", deadline=deadline):
        pass


async def page(host):
    async with host_clock.turn(host, "page"):
        pass


async def test_plain_then_page_waits_the_gap(clock):
    await plain("jobs.alpha.test")
    start = clock.t
    await page("jobs.alpha.test")
    assert clock.t - start == pytest.approx(6.0)


async def test_page_then_plain_waits_the_gap(clock):
    await page("jobs.alpha.test")
    start = clock.t
    await plain("jobs.alpha.test")
    assert clock.t - start == pytest.approx(6.0)


async def test_two_doors_of_two_sites_do_not_wait(clock):
    await plain("jobs.alpha.test")
    start = clock.t
    await page("jobs.beta.test")
    assert clock.t == start


async def test_plain_waits_while_a_tab_is_open_and_ends_at_its_deadline(clock):
    start = clock.t
    async with host_clock.turn("jobs.alpha.test", "page"):
        with pytest.raises(groups.TurnTimeUp):
            await plain("jobs.alpha.test", deadline=start + 3.0)
    assert clock.t == pytest.approx(start + 3.0)
    assert not host_clock._plain_in_flight


async def test_plain_inside_a_tab_of_its_own_key_ends_at_its_deadline_not_a_hang(clock):
    # the nesting a caller must not make: pinned so a caller that does is seen at once
    start = clock.t
    async with host_clock.turn("a.alpha.test", "page"):
        with pytest.raises(groups.TurnTimeUp):
            await plain("b.alpha.test", deadline=start + 2.0)


async def test_subdomain_and_domain_share_a_key(clock):
    await plain("www.alpha.test")
    start = clock.t
    await page("jobs.alpha.test")
    assert clock.t - start == pytest.approx(6.0)


async def test_hosts_of_a_calm_system_share_the_group_key_and_others_do_not(clock, monkeypatch):
    monkeypatch.setattr(groups, "group_of_host", lambda h: "system:calm" if h.endswith(".sys.test") else h)
    monkeypatch.setattr(groups, "is_calm", lambda g: g == "system:calm")
    monkeypatch.setattr(groups, "floor_seconds", lambda g: 2.0)
    await plain("a.sys.test")
    start = clock.t
    await page("b.sys.test")
    assert clock.t - start == pytest.approx(6.0)
    monkeypatch.setattr(groups, "is_calm", lambda g: False)
    host_clock.reset()
    await plain("a.one.test")
    start = clock.t
    await page("b.two.test")
    assert clock.t == start


async def test_a_runbook_or_added_pace_raises_the_gap(clock, monkeypatch):
    monkeypatch.setattr(added, "floor_for_domain", lambda d: 30.0)
    await plain("jobs.alpha.test")
    start = clock.t
    await page("jobs.alpha.test")
    assert clock.t - start == pytest.approx(30.0)


async def test_a_calm_systems_floor_raises_the_gap(clock, monkeypatch):
    monkeypatch.setattr(groups, "group_of_host", lambda h: "system:calm")
    monkeypatch.setattr(groups, "is_calm", lambda g: True)
    monkeypatch.setattr(groups, "floor_seconds", lambda g: 20.0)
    await page("a.sys.test")
    start = clock.t
    await plain("b.sys.test")
    assert clock.t - start == pytest.approx(20.0)


async def test_crawl_delay_is_not_part_of_the_cross_gap(clock, monkeypatch):
    monkeypatch.setattr(registry, "pace_for_domain", lambda d: 0.0)
    await plain("jobs.alpha.test")
    start = clock.t
    await page("jobs.alpha.test")
    assert clock.t - start == pytest.approx(6.0)  # nothing read from robots.txt reaches it


async def test_a_learning_style_request_stamps_like_any_other(clock):
    async with host_clock.turn("jobs.alpha.test", "plain"):
        pass
    assert host_clock._plain_end


async def test_plain_page_and_lease_together_do_not_deadlock(clock):
    async def lane(door):
        for _ in range(3):
            lease = asyncio.Lock()  # the real nesting: lease, then the tab or request
            async with lease:
                await (page if door == "page" else plain)("jobs.alpha.test")

    await asyncio.wait_for(asyncio.gather(lane("page"), lane("plain"), lane("plain")), 5)
    assert not host_clock._open_tabs and not host_clock._plain_in_flight


async def test_error_and_cancel_clear_what_is_open(clock):
    with pytest.raises(RuntimeError):
        async with host_clock.turn("jobs.alpha.test", "plain"):
            raise RuntimeError("dies")
    with pytest.raises(RuntimeError):
        async with host_clock.turn("jobs.alpha.test", "page"):
            raise RuntimeError("dies")
    assert not host_clock._open_tabs and not host_clock._plain_in_flight

    async def held():
        async with host_clock.turn("jobs.alpha.test", "page"):
            await asyncio.sleep(10)

    task = asyncio.create_task(held())
    await asyncio.sleep(0)
    assert host_clock._open_tabs
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not host_clock._open_tabs


def test_only_turn_and_reset_are_public():
    public = {n for n in vars(host_clock) if not n.startswith("_") and callable(getattr(host_clock, n))
              and getattr(getattr(host_clock, n), "__module__", None) == host_clock.__name__}
    assert public == {"turn", "reset"}


def test_the_production_groups_clock_is_monotonic():
    # read from the source: reloading the module would split the exception classes the other tests share
    import inspect

    assert "now: Callable[[], float] = time.monotonic" in inspect.getsource(groups)


# --- the fetcher's door ---------------------------------------------------------------------------------------------


async def test_a_request_the_scan_yields_stamps_nothing(clock):
    from app.jobsearch.fetch import polite
    from tests.jobsearch.test_one_site_at_a_time import Counting, _fetcher

    site = Counting()
    fetch = _fetcher(site)
    fetch.learning = True
    night = groups.Night("2026-12-01", rng=random.Random(1))
    async with night.turn("plain.test", "p1"):
        with pytest.raises(polite.ScanFirst):
            await fetch.get("https://plain.test/jobs")
    assert not host_clock._plain_end and not host_clock._plain_in_flight


async def test_a_plain_request_waits_for_a_tab_and_is_a_late_turn_not_a_refusal(clock):
    from app.jobsearch.fetch import host_stops, polite
    from tests.jobsearch.test_one_site_at_a_time import Counting, _fetcher

    site = Counting()
    fetch = _fetcher(site)
    fetch.deadline = clock.t + 4.0
    async with host_clock.turn("plain.test", "page"):
        with pytest.raises(polite.TurnLate):
            await fetch.get("https://plain.test/jobs")
    assert site.most == 0, "nothing was sent"
    assert host_stops.stopped_reason("plain.test") is None
