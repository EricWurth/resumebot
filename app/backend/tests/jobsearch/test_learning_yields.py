"""Learning yields to the night's scan (docs/PRD.md 29.2; the owner, 2026-12-01: "no reason to let learning get in the
way of Scanning. Makes sense to separate them."). A site project's learning reads (a skill's trial, the check) rank
last for a group's lease, are turned away while the scan holds, waits for or has planned the group, and are paced on
a pacer of their own. Every site and job system here is made up; the clock and the sleep are replaced."""

import asyncio
import random
from types import SimpleNamespace

import pytest

from app.jobsearch import adapters
from app.jobsearch.fetch import groups, polite
from app.sites import registry
from tests.jobsearch.test_one_site_at_a_time import SYS_A, SYS_B, Counting, Holder, _fetcher


def _learner(site):
    fetch = _fetcher(site)
    fetch.learning = True
    return fetch


@pytest.fixture
def systems(monkeypatch):
    """Two made-up job systems, `sysa` and `sysb`, each with hosts under `<name>.test`; no night, no real sleep."""
    boards = {"sysa.test": SimpleNamespace(key="sysa", kind="job_system", public_api=True),
              "sysb.test": SimpleNamespace(key="sysb", kind="job_system", public_api=False)}

    def for_host(host):
        host = (host or "").lower()
        return next((r for d, r in boards.items() if host == d or host.endswith("." + d)), None)

    real = registry.current()

    class Stand:
        runbooks = list(boards.values())

        def __getattr__(self, name):
            return getattr(real, name)

    async def nap(_):
        await asyncio.sleep(0)

    monkeypatch.setattr(registry, "for_host", for_host)
    monkeypatch.setattr(registry, "current", Stand)
    monkeypatch.setitem(adapters.ADAPTERS, "sysa", object())
    monkeypatch.setitem(adapters.ADAPTERS, "sysb", object())
    monkeypatch.setattr(groups, "sleep", nap)
    monkeypatch.setattr(groups, "ACTIVE", None)
    return boards


@pytest.fixture(autouse=True)
def clean():
    groups._LEARN.clear()
    groups._DEFAULT.clear()
    yield
    groups._LEARN.clear()
    groups._DEFAULT.clear()


async def test_a_learning_request_is_turned_away_while_the_scan_holds_the_job_system_and_asks_nothing(systems):
    site = Counting()
    async with Holder(SYS_A, "a1", groups.TURN):
        with pytest.raises(polite.ScanFirst) as first:
            await _learner(site).get("https://t2.sysa.test/jobs")
    assert isinstance(first.value, polite.TurnLate) and isinstance(first.value, polite.Rested)
    assert site.most == 0, "no request was sent"


async def test_a_learning_request_is_turned_away_from_a_plain_host_the_scan_holds(systems):
    site = Counting()
    night = groups.Night("2026-12-01", rng=random.Random(1))
    async with night.turn("plain.test", "p1"):
        with pytest.raises(polite.ScanFirst):
            await _learner(site).get("https://plain.test/jobs")
    assert site.most == 0
    await _learner(site).get("https://plain.test/jobs")  # the scan is done with it: learning reads it
    assert site.most == 1


async def test_scan_reading_is_true_for_a_holder_a_waiter_a_planned_site_and_a_started_group(systems, monkeypatch):
    assert groups.scan_reading(SYS_A) is False
    async with Holder(SYS_A, "a1", groups.LEARN):
        assert groups.scan_reading(SYS_A) is False, "only learning holds it"
    async with Holder(SYS_A, "a1", groups.SINGLE):
        assert groups.scan_reading(SYS_A) is True
        assert groups.scan_reading(SYS_B) is False
    night = groups.Night("2026-12-01")
    monkeypatch.setattr(groups, "ACTIVE", night)
    night.add("s1", SYS_A, SYS_A)
    night.add("p1", SYS_B, "browser")  # a page site's lane is the one browser; its group still counts
    assert groups.scan_reading(SYS_A) and groups.scan_reading(SYS_B)
    night.done("s1")
    night.done("p1")
    assert not groups.scan_reading(SYS_A) and not groups.scan_reading(SYS_B)
    night.started.add(SYS_A)  # begun and still sleeping its start offset
    assert groups.scan_reading(SYS_A)
    night.waited.add(SYS_A)
    assert not groups.scan_reading(SYS_A)
    night.add("s2", SYS_A, SYS_A)
    night.end = groups.now() - 1.0  # the night is over
    assert not groups.scan_reading(SYS_A)


async def test_a_learner_queued_behind_a_learner_is_turned_away_when_the_scan_queues(systems):
    got: list[str] = []

    async def learner():
        async with groups.site_turn(SYS_A, "l2", groups.LEARN):
            got.append("learner")

    async def scan():
        async with groups.site_turn(SYS_A, "a1", groups.TURN):
            got.append("scan")

    async with Holder(SYS_A, "l1", groups.LEARN):
        queued = asyncio.ensure_future(learner())
        await asyncio.sleep(0)
        turn = asyncio.ensure_future(scan())
        await asyncio.sleep(0)
        with pytest.raises(groups.ScanHasIt):
            await queued
        assert not turn.done(), "the scan waits for the learner's request that is in flight, no longer"
    await turn
    assert got == ["scan"]
    lease = groups._lease(SYS_A)
    assert lease.site is None and lease.holders == [] and lease.queue == []


async def test_the_lease_goes_to_the_first_waiter_that_is_not_learning(systems):
    order: list[str] = []

    async def wait(name, kind):
        async with groups.site_turn(SYS_B, name, kind):
            order.append(name)

    async with Holder(SYS_B, "h", groups.LEARN):
        learner = asyncio.ensure_future(wait("l", groups.LEARN))
        await asyncio.sleep(0)
        batch = asyncio.ensure_future(wait("b", groups.BATCH))
        await asyncio.sleep(0)
        with pytest.raises(groups.ScanHasIt):
            await learner
    await batch
    assert order == ["b"]


@pytest.fixture
def paced(monkeypatch):
    clock = [1000.0]
    slept: list[float] = []

    async def sleep(seconds):
        slept.append(seconds)
        clock[0] += seconds

    monkeypatch.setattr(groups, "now", lambda: clock[0])
    monkeypatch.setattr(groups, "sleep", sleep)
    night = groups.Night("2026-12-01", rng=random.Random(2))
    monkeypatch.setattr(groups, "ACTIVE", night)
    return type("Paced", (), {"clock": clock, "slept": slept, "night": night})


async def test_a_learning_request_moves_nothing_of_the_nights_pacer_or_count(systems, paced):
    """Old: a learning request set the night's `last_visit` and called `took()`, so the scan's next request waited a
    board gap and the night's saved count (`done`) grew. New: the night's pacer is only read."""
    pacer = paced.night.pacer(SYS_B)
    pacer.last, pacer.last_visit, pacer.left, pacer.done = 990.0, "board-x", 5, 2
    await groups.pace_wait("a.sysb.test", 1.0, learning=True)
    assert (pacer.last, pacer.last_visit, pacer.left, pacer.done) == (990.0, "board-x", 5, 2)
    assert groups._LEARN[SYS_B].last == paced.clock[0]


async def test_a_learning_request_waits_the_floor_since_the_nights_last_request_without_writing_it(systems, paced):
    pacer = paced.night.pacer(SYS_B)
    pacer.last = paced.clock[0]
    await groups.pace_wait("a.sysb.test", 1.0, learning=True)
    assert sum(paced.slept) == pytest.approx(groups.floor_seconds(SYS_B))
    assert pacer.last == 1000.0


async def test_a_scan_request_right_after_a_learning_request_still_waits_the_groups_floor(systems, paced):
    await groups.pace_wait("a.sysb.test", 1.0, learning=True)
    paced.slept.clear()
    await groups.pace_wait("a.sysb.test", 1.0)
    assert sum(paced.slept) == pytest.approx(groups.floor_seconds(SYS_B))


async def test_a_learner_whose_pace_wait_ends_after_the_scan_took_the_group_sends_nothing(systems, monkeypatch):
    site = Counting()
    holders: list[Holder] = []

    async def nap(_):  # while the learner sleeps its pace, the scan takes the group's lease
        holders.append(Holder(SYS_A, "a1", groups.TURN))
        await holders[0].held.wait()

    monkeypatch.setattr(groups, "sleep", nap)
    groups._LEARN[SYS_A] = groups.Pacer(groups.floor_seconds(SYS_A))
    groups._LEARN[SYS_A].last = groups.now()
    try:
        with pytest.raises(polite.ScanFirst):
            await _learner(site).get("https://t2.sysa.test/jobs")
    finally:
        for holder in holders:
            holder.release.set()
            await holder.task
    assert site.most == 0


async def test_a_learning_wait_that_would_pass_the_reads_deadline_ends_the_read_and_sleeps_nothing(systems, paced):
    """R-PACE-11: a learning request's own pace never sleeps past the read's end; the read ends, nothing is paced."""
    await groups.pace_wait("a.sysb.test", 1.0, learning=True)
    paced.slept.clear()
    last = groups._LEARN[SYS_B].last
    assert groups.floor_seconds(SYS_B) > 0.1
    with pytest.raises(groups.TurnTimeUp):
        await groups.pace_wait("a.sysb.test", 1.0, learning=True, deadline=paced.clock[0] + 0.1)
    assert paced.slept == []
    assert groups._LEARN[SYS_B].last == last


async def test_a_learning_wait_that_fits_the_deadline_still_sleeps_its_floor(systems, paced):
    await groups.pace_wait("a.sysb.test", 1.0, learning=True)
    paced.slept.clear()
    await groups.pace_wait("a.sysb.test", 1.0, learning=True, deadline=paced.clock[0] + 100000.0)
    assert sum(paced.slept) == pytest.approx(groups.floor_seconds(SYS_B))
