"""Read groups (the owner, 2026-11-20: a job system's sites are read as one group, one at a time; groups side by side;
the night's window is spread over each group's requests with a random pad and a skewed wait). Every site and job system
here is made up, the clock and the sleep are replaced, and every draw is seeded."""

import asyncio
import importlib.util
import random
import shutil
import statistics
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, select, text

from app import db
from app.jobsearch import adapters
from app.jobsearch.browser import items as bd
from app.jobsearch.fetch import groups, natural
from app.jobsearch.models import ReadGroup
from app.jobsearch.postings import site_reads
from app.sites import registry
from tests.support import DEFAULT_OWNER as OWNER

NOW = datetime(2026, 11, 20, 22, 0, tzinfo=UTC)


@pytest.fixture
def systems(monkeypatch):
    """Two made-up job systems, `sysa` (a public API feed) and `sysb` (its own back end), each with hosts under
    `<name>.test`; every other host is its own group."""
    boards = {"sysa.test": SimpleNamespace(key="sysa", kind="job_system", public_api=True),
              "sysb.test": SimpleNamespace(key="sysb", kind="job_system", public_api=False)}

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
    monkeypatch.setitem(adapters.ADAPTERS, "sysa", object())
    monkeypatch.setitem(adapters.ADAPTERS, "sysb", object())
    return boards


# --- the group ---


def test_a_site_read_through_a_job_systems_reader_is_in_its_group_and_any_other_site_is_its_own(systems):
    assert groups.group_of("sysa", "acme.example.test") == "system:sysa"
    assert groups.group_of("not-read", "acme.example.test") == "acme.example.test"
    assert groups.group_of(None, "www.Own.example.test.") == "own.example.test"
    assert groups.group_of_host("acme.sysa.test") == groups.group_of_host("beta.sysa.test") == "system:sysa"
    assert groups.group_of_host("acme.sysb.test") == "system:sysb"
    assert groups.group_of_host("plain.test") == "plain.test"


def test_a_public_api_feed_may_wait_less_than_the_sites_own_back_end(systems):
    assert groups.floor_seconds("system:sysa") == groups.PUBLIC_API_FLOOR < groups.OWN_BACKEND_FLOOR
    assert groups.floor_seconds("system:sysb") == groups.OWN_BACKEND_FLOOR
    assert groups.floor_seconds("plain.test") == 0.0


# --- one read at a time in a group, groups side by side ---


async def test_no_two_reads_of_a_group_run_at_once_while_two_groups_run_together(systems, monkeypatch):
    async def nap(_):
        await asyncio.sleep(0)

    monkeypatch.setattr(groups, "sleep", nap)
    night = groups.Night("2026-11-20", rng=random.Random(1))
    inside: dict[str, int] = {}
    most: dict[str, int] = {}
    together = 0

    async def read(group):
        nonlocal together
        async with night.turn(group):
            inside[group] = inside.get(group, 0) + 1
            most[group] = max(most.get(group, 0), inside[group])
            together = max(together, sum(1 for n in inside.values() if n))
            for _ in range(5):
                await asyncio.sleep(0)
            inside[group] -= 1

    await asyncio.gather(*[read("system:sysa") for _ in range(4)], *[read("system:sysb") for _ in range(4)])
    assert most == {"system:sysa": 1, "system:sysb": 1}
    assert together == 2, "different groups were read side by side"


# --- the night's sequence ---


def test_each_group_starts_at_its_own_offset_within_ten_minutes_and_the_same_one_all_night():
    night = groups.Night("2026-11-20")
    offsets = {g: night.offset(g) for g in ("system:sysa", "system:sysb", "plain.test", "other.test")}
    assert all(0 <= o < 600 for o in offsets.values())
    assert len(set(offsets.values())) == 4
    assert offsets == {g: night.offset(g) for g in offsets}
    assert groups.Night("2026-11-21").offset("plain.test") != offsets["plain.test"]


async def test_a_group_waits_for_its_offset_before_its_first_read_only(monkeypatch):
    slept, clock = [], [100.0]
    monkeypatch.setattr(groups, "now", lambda: clock[0])

    async def sleep(seconds):
        slept.append(seconds)

    monkeypatch.setattr(groups, "sleep", sleep)
    night = groups.Night("2026-11-20")
    async with night.turn("plain.test"):
        pass
    async with night.turn("plain.test"):
        pass
    assert len(slept) == 1 and slept[0] == pytest.approx(night.offset("plain.test"))


def test_the_order_inside_a_group_differs_between_two_nights_and_is_stable_within_one():
    sites = [f"site{n}" for n in range(12)]
    one, two = groups.Night("2026-11-20"), groups.Night("2026-11-21")
    assert one.order("system:sysa", sites) == one.order("system:sysa", sites)
    assert one.order("system:sysa", sites) != two.order("system:sysa", sites)
    assert sorted(one.order("system:sysa", sites)) == sorted(sites)


def test_what_was_left_unread_goes_first():
    night = groups.Night("2026-11-20")
    out = night.order("g", [f"s{n}" for n in range(10)], lambda s: s in ("s3", "s8"))
    assert set(out[:2]) == {"s3", "s8"}


def test_the_reads_are_put_in_the_nights_order_group_by_group(systems):
    def read(group, n):
        return site_reads.SiteRead(SimpleNamespace(url=f"https://{n}.example.test"), None, None, group)

    reads = [read("system:sysa", n) for n in range(6)] + [read("plain.test", 9)] + [read("system:sysa", 7)]
    out = site_reads.ordered(groups.Night("2026-11-20"), reads)
    assert [r.group_key for r in out].count("system:sysa") == 7 and len(out) == 8
    keys = [r.group_key for r in out]
    blocks = [k for i, k in enumerate(keys) if i == 0 or keys[i - 1] != k]
    assert sorted(blocks) == ["plain.test", "system:sysa"], "a group is kept together, whichever begins"
    other = site_reads.ordered(groups.Night("2026-11-21"), reads)
    assert [r.site.url for r in out] != [r.site.url for r in other]
    starts = {site_reads.ordered(groups.Night(f"2026-12-{d:02d}"), reads)[0].group_key for d in range(1, 16)}
    assert starts == {"plain.test", "system:sysa"}, "the group that begins is drawn again each night"


# --- the browser queue's page pace, counted per group ---


async def test_the_natural_pace_is_counted_for_the_group_not_the_host(js, systems):
    rng = random.Random(3)
    async with db.session_factory()() as session:
        first = await bd.page_turn(session, OWNER, "acme.sysa.test", NOW, rng)
        second = await bd.page_turn(session, OWNER, "beta.sysa.test", NOW, rng)
        other = await bd.page_turn(session, OWNER, "plain.test", NOW, rng)
        await session.commit()
        rows = {r.group_key: r for r in (await session.scalars(select(ReadGroup))).all()}
    assert first == 0.0 and second > 0, "the second host of the job system waits the group's gap"
    assert other == 0.0, "another group's pages are its own"
    assert set(rows) == {"system:sysa", "plain.test"}
    assert rows["system:sysa"].pages_since_break == 2


def test_the_migration_makes_the_table_once(tmp_path, schema_template):
    path = db.BACKEND_DIR / "migrations" / "versions" / "0179_read_groups.py"
    spec = importlib.util.spec_from_file_location("migration_0179", path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    shutil.copyfile(schema_template, tmp_path / "a.db")
    engine = create_engine(f"sqlite:///{(tmp_path / 'a.db').as_posix()}")
    with engine.begin() as connection:
        connection.execute(text("DROP TABLE js_read_groups"))
        with Operations.context(MigrationContext.configure(connection)):
            m.upgrade()
            m.upgrade()
        assert connection.execute(text("SELECT count(*) FROM js_read_groups")).scalar() == 0


# --- spreading the window ---


def _finish(seed: int, window=36000.0, left=100, floor=0.0) -> float:
    pacer = groups.Pacer(floor, random.Random(seed))
    pacer.end, pacer.left = window, left
    at = 0.0
    for _ in range(left):
        at += pacer.gap(at)
        pacer.took()
    return at


def test_a_groups_waits_fill_the_window_and_finish_before_its_end_at_an_unpredictable_point():
    ends = [_finish(seed) for seed in range(40)]
    assert 0.6 * 36000 < statistics.mean(ends) < 1.05 * 36000, "the requests trickle over the window"
    assert len({round(e) for e in ends}) > 30, "the finish is not one fixed moment"


def test_the_requests_planned_are_padded_by_a_new_random_share_each_night_and_group(systems):
    pads = {}
    for night_key in ("2026-11-20", "2026-11-21", "2026-11-22"):
        for group in ("system:sysa", "system:sysb"):
            night = groups.Night(night_key, window_seconds=36000)
            night.expect(group, 10)
            pads[night_key, group] = night.pacer(group).left
    assert all(30 * 1.1 <= n <= 30 * 1.5 + 1 for n in pads.values())
    assert len(set(pads.values())) > 3, "the plan differs nightly and between groups"
    night = groups.Night("2026-11-20", window_seconds=36000)
    night.expect("system:sysa", 10, last_requests=200)
    night.expect("system:sysa", 10, last_requests=200)
    assert 220 <= night.pacer("system:sysa").left <= 300, "last night's count stands once for the group"


def test_the_waits_vary_with_no_fixed_interval_and_keep_the_planned_mean():
    rng = random.Random(5)
    waits = [groups.draw(100.0, 0.0, rng) for _ in range(20000)]
    assert len({round(w, 4) for w in waits}) > 19000
    assert statistics.mean(waits) == pytest.approx(100.0, rel=0.08)
    assert statistics.stdev(waits) > 30
    long = [w for w in waits if w > 2.0 * 100.0 / 1.25]
    assert 0.05 < len(long) / len(waits) < 0.25, "about one request in ten pauses longer"
    assert max(waits) <= 5 * 4 * 100.0


def test_the_floor_holds_when_there_are_many_requests_for_a_short_window():
    pacer = groups.Pacer(6.0, random.Random(2))
    pacer.end, pacer.left = 100.0, 10000
    assert all(pacer.gap(0.0) >= 6.0 for _ in range(200))
    assert pacer.gap(0.0, host_pace=30.0) >= 30.0, "a host's own pace holds too"


def test_when_the_window_is_over_the_rest_finish_at_the_floor_not_dropped():
    pacer = groups.Pacer(6.0, random.Random(2))
    pacer.end, pacer.left = 100.0, 50
    assert pacer.gap(500.0) == 6.0


def test_a_back_off_doubles_the_floor_never_past_the_cap_and_the_gap_is_never_under_it():
    pacer = groups.Pacer(6.0, random.Random(2))
    assert pacer.slow(2.0, 60.0) == 12.0 and pacer.slow(2.0, 60.0) == 24.0
    assert pacer.slow(2.0, 60.0) == 48.0 and pacer.slow(2.0, 60.0) == 60.0 and pacer.slow(2.0, 60.0) == 60.0
    pacer.end, pacer.left = 100.0, 10000
    assert all(pacer.gap(0.0) >= 60.0 for _ in range(50))


def test_a_back_off_on_one_host_of_a_job_system_slows_every_host_of_it_and_no_plain_host(systems):
    assert groups.slow_down("acme.sysb.test", 2.0, 60.0) == groups.OWN_BACKEND_FLOOR * 2
    assert groups._pacer_of(groups.group_of_host("beta.sysb.test")).floor == groups.OWN_BACKEND_FLOOR * 2
    assert groups.slow_down("plain.test", 2.0, 60.0) == 0.0
    assert groups._pacer_of(groups.group_of_host("a.sysa.test")).floor == groups.PUBLIC_API_FLOOR


async def test_a_new_search_day_starts_the_group_at_its_own_floor_again(js, systems):
    groups.slow_down("acme.sysb.test", 2.0, 60.0)
    assert groups._pacer_of(groups.group_of_host("acme.sysb.test")).floor == groups.OWN_BACKEND_FLOOR * 2
    async with db.session_factory()() as session:
        await groups.begin(session, OWNER, NOW, [])
    assert groups._pacer_of(groups.group_of_host("acme.sysb.test")).floor == groups.OWN_BACKEND_FLOOR


def test_the_spacing_is_worked_out_again_after_a_slow_read():
    pacer = groups.Pacer(0.0, random.Random(2))
    pacer.end, pacer.left = 1000.0, 10
    before = pacer.gap(0.0, held=True)
    after = pacer.gap(500.0, held=True)  # a slow read used half the window
    assert before == 100.0 and after == 50.0


async def test_a_job_systems_requests_wait_its_group_floor_and_a_plain_host_waits_for_no_group(systems, monkeypatch):
    slept, clock = [], [0.0]
    monkeypatch.setattr(groups, "now", lambda: clock[0])

    async def sleep(seconds):
        slept.append(seconds)
        clock[0] += seconds

    monkeypatch.setattr(groups, "sleep", sleep)
    for _ in range(3):
        await groups.pace_wait("acme.sysa.test", 1.0)
    assert len(slept) == 2 and all(s >= groups.PUBLIC_API_FLOOR - 1e-9 for s in slept)
    slept.clear()
    clock[0] = 0.0
    for _ in range(3):
        await groups.pace_wait("a.sysb.test", 1.0)
    assert all(s >= groups.OWN_BACKEND_FLOOR - 1e-9 for s in slept)
    slept.clear()
    await groups.pace_wait("plain.test", 1.0)
    await groups.pace_wait("plain.test", 1.0)
    assert slept == []


async def test_a_nights_count_of_requests_is_kept_for_the_next(js, systems):
    async with db.session_factory()() as session:
        night = await groups.begin(session, OWNER, NOW, ["system:sysa"] * 2)
        night.pacer("system:sysa").done = 17
        await night.save(session, OWNER)
        await session.commit()
    groups._NIGHTS.clear()
    async with db.session_factory()() as session:
        again = await groups.begin(session, OWNER, NOW + timedelta(days=1), ["system:sysa"] * 2)
    assert 18 <= again.pacer("system:sysa").left <= 26, "last night's 17 requests, padded"


async def _plan_after(rest_ended: timedelta | None, why: str) -> float:
    from app.jobsearch.models import BrowserDomain, ReadGroup

    async with db.session_factory()() as session:
        session.add(ReadGroup(owner=OWNER, group_key="system:sysa", last_requests=5))
        if rest_ended is not None:
            session.add(BrowserDomain(owner=OWNER, domain="system:sysa", stopped_at=NOW - timedelta(hours=8),
                                      stopped_until=NOW - rest_ended, stopped_for=why))
        await session.commit()
    groups._NIGHTS.clear()
    async with db.session_factory()() as session:
        night = await groups.begin(session, OWNER, NOW, ["system:sysa"] * 40)
    return night.pacer("system:sysa").left


async def test_a_night_that_ended_in_a_rest_does_not_plan_the_next_by_its_small_count(js, systems):
    from app.jobsearch.fetch import host_stops

    left = await _plan_after(timedelta(0), f"{host_stops.REST_WORDS} (a made-up rest)")
    assert 40 * 3 * 1.1 <= left <= 40 * 3 * 1.5 + 1, "planned as a system never read: a few pages a site"


async def test_a_rest_that_ended_a_day_ago_leaves_last_nights_count_the_plan(js, systems):
    from app.jobsearch.fetch import host_stops

    left = await _plan_after(timedelta(hours=25), f"{host_stops.REST_WORDS} (a made-up rest)")
    # no per-board figure stored, so the default pages for each of the 40 boards owed, padded (was one request a board)
    assert 40 * 3 * 1.1 <= left <= 40 * 3 * 1.5 + 1, "the 5 stored are fewer than the boards owed"


# --- the browser queue: one item of a group leased at a time (`takeable` busy check) ---


async def _waiting_and_leased(leased_domain: str, waiting_domains: list[str]) -> list[str]:
    from app.jobsearch.browser import pace as bp
    from app.jobsearch.browser import takeable
    from app.jobsearch.models import BrowserItem

    def item(n: int, domain: str, state: str) -> BrowserItem:
        return BrowserItem(
            owner=OWNER, kind=bp.READ, target=f"t{n}", link=f"https://{domain}/jobs/{n}", domain=domain, state=state,
            tries=0, next_at=NOW, priority=0, order_at=NOW - timedelta(minutes=n),
            created_at=NOW - timedelta(seconds=n))

    rows = [item(0, leased_domain, "leased")] + [item(n, d, "waiting") for n, d in enumerate(waiting_domains, 1)]
    async with db.session_factory()() as session:
        session.add_all(rows)
        await session.commit()
        taker = takeable.Taker(OWNER, bp.WORKER, (bp.READ,), code_first=False, owners_only=False)
        return sorted(r.domain for r, _ in await takeable.ask(session, taker, NOW))


async def test_two_browser_items_of_one_read_group_are_never_leased_at_once_but_two_groups_are(js, systems):
    got = await _waiting_and_leased("acme.sysa.test", ["beta.sysa.test", "acme.sysb.test", "plain.test"])
    assert "beta.sysa.test" not in got, "a second item of the leased item's group waits"
    assert got == ["acme.sysb.test", "plain.test"], "other groups are taken beside it"


# --- an owner's one-off try of one site: no night's start offset, no window spreading, the pace stays ---


async def test_a_one_off_try_goes_out_without_the_start_offset_and_a_night_read_still_waits_for_it(
        js, systems, monkeypatch):
    slept, clock = [], [100.0]
    monkeypatch.setattr(groups, "now", lambda: clock[0])

    async def sleep(seconds):
        slept.append(seconds)
        clock[0] += seconds

    monkeypatch.setattr(groups, "sleep", sleep)
    async with db.session_factory()() as session:
        with groups.one_off():
            tried = await groups.begin(session, OWNER, NOW, ["system:sysa"])
            assert groups.ACTIVE is not tried, "a try never becomes the night being read"
            async with tried.turn("system:sysa"):
                pass
        assert slept == [], "the try's first read did not wait for a start offset"
        night = await groups.begin(session, OWNER, NOW, ["system:sysa"])
        async with night.turn("system:sysa"):
            pass
    assert len(slept) == 1 and slept[0] == pytest.approx(night.offset("system:sysa") - 0.0, abs=1e-6)


async def test_a_one_off_trys_requests_keep_the_groups_pace_and_are_not_spread_over_the_nights_window(
        js, systems, monkeypatch):
    slept, clock = [], [0.0]
    monkeypatch.setattr(groups, "now", lambda: clock[0])

    async def sleep(seconds):
        slept.append(seconds)
        clock[0] += seconds

    monkeypatch.setattr(groups, "sleep", sleep)
    async with db.session_factory()() as session:
        night = await groups.begin(session, OWNER, NOW, ["system:sysa"])  # a night with a long window set up
        night.pacer("system:sysa").end, night.pacer("system:sysa").left = 10_000.0, 2
        with groups.one_off():
            await groups.pace_wait("acme.sysa.test", 1.0)
            await groups.pace_wait("acme.sysa.test", 1.0)
    assert len(slept) == 1
    assert groups.PUBLIC_API_FLOOR - 1e-9 <= slept[0] < 2 * groups.PUBLIC_API_FLOOR + 1, "the group's pace, not 5000 s"


# --- the read's own time limit holds against the pace (a night's read stalled for hours past its limit, 2026-11-23) ---


async def test_a_nights_window_is_no_longer_than_the_time_the_read_has_left(js, systems, monkeypatch):
    """The night's requests were spread over the whole off-hours window (six hours) while the read had three: the
    read's last boards waited, with nothing logged, for a pace worked out for a window it was never given."""
    from app.jobsearch.fetch import polite

    groups._NIGHTS.clear()
    at = datetime(2026, 11, 23, 6, 5, tzinfo=UTC)
    token = polite.READ_BY.set(groups.now() + 3 * 3600)
    try:
        async with db.session_factory()() as session:
            night = await groups.begin(session, OWNER, at, ["system:sysa"])
    finally:
        polite.READ_BY.reset(token)
        groups._NIGHTS.clear()
    assert night.end is not None
    assert night.end - night.began <= 3 * 3600 + 1, "the pace is spread over the read's own time, not the window's"


async def test_a_paced_wait_never_runs_past_the_reads_deadline(systems, monkeypatch):
    slept, clock = [], [100.0]
    monkeypatch.setattr(groups, "now", lambda: clock[0])

    async def sleep(seconds):
        slept.append(seconds)
        clock[0] += seconds

    monkeypatch.setattr(groups, "sleep", sleep)
    night = groups.Night("n", window_seconds=20_000.0)
    night.pacer("system:sysa").left = 2  # two requests left for a long window: a wait of hours, as planned
    monkeypatch.setattr(groups, "ACTIVE", night)
    await groups.pace_wait("acme.sysa.test", 1.0)
    with pytest.raises(groups.TurnTimeUp):  # the cut wait ends the read's turn: nothing is sent (fetch-pacing-05)
        await groups.pace_wait("acme.sysa.test", 1.0, deadline=clock[0] + 30.0)
    assert slept == [], "the cut wait ends the read at once; it is not slept to the deadline"


async def test_a_wait_that_would_reach_the_reads_end_ends_the_read_without_sleeping(systems, monkeypatch):
    slept, clock = [], [100.0]
    monkeypatch.setattr(groups, "now", lambda: clock[0])

    async def sleep(seconds):
        slept.append(seconds)
        clock[0] += seconds

    monkeypatch.setattr(groups, "sleep", sleep)
    night = groups.Night("n", window_seconds=4 * 3600.0)
    night.pacer("system:sysa").left = 2  # after the first, one request left for four hours: the gap is the window
    monkeypatch.setattr(groups, "ACTIVE", night)
    await groups.pace_wait("acme.sysa.test", 1.0)
    slept.clear()
    with pytest.raises(groups.TurnTimeUp):
        await groups.pace_wait("acme.sysa.test", 1.0, deadline=clock[0] + 30.0)
    assert slept == [], "a wait that reaches the read's end is not slept holding the group's turn"


# --- a job system is read the way one person visits one employer's board at a time (the owner, 2026-11-27) ---


@pytest.fixture
def paced(systems, monkeypatch):
    """The clock and the sleep the test's own: `slept` is every wait, the clock moves by it. No night, no one-off."""
    clock = [1000.0]
    slept: list[float] = []

    async def sleep(seconds):
        slept.append(seconds)
        clock[0] += seconds

    monkeypatch.setattr(groups, "now", lambda: clock[0])
    monkeypatch.setattr(groups, "sleep", sleep)
    monkeypatch.setattr(groups, "ACTIVE", None)
    groups._DEFAULT.clear()
    yield SimpleNamespace(clock=clock, slept=slept)
    groups._DEFAULT.clear()


async def _as_a_visit(*reads):
    """Each of `reads` is (the host, the site holding the lease) read as the night's reads and the code worker do."""
    token = groups.nightly()
    try:
        for host, site in reads:
            async with groups.site_turn("system:sysb", site, groups.SINGLE):
                await groups.pace_wait(host, 1.0)
    finally:
        groups._NIGHTLY.reset(token)


async def test_a_job_systems_first_read_of_the_night_waits_a_spread_over_the_first_minutes(paced):
    """Old: the night's first read of a job system went out at once at the stroke of the hour (found 2026-11-27: at
    01:00:09 and 01:00:29 on two nights). New: it waits a start spread, drawn at random up to START_WITHIN seconds."""
    firsts = []
    for n in range(8):
        groups._DEFAULT.clear()
        paced.slept.clear()
        paced.clock[0] += groups.QUIET_SECONDS
        groups._pacer_of("system:sysb").rng = random.Random(n)
        await _as_a_visit(("a.sysb.test", "a"))
        firsts.append(sum(paced.slept))
    assert all(0.0 <= f <= groups.START_WITHIN for f in firsts)
    assert len({round(f) for f in firsts}) > 4 and max(firsts) > 60.0, "drawn, spread over minutes, not a fixed wait"


async def test_going_from_one_employers_board_to_the_next_waits_a_visit_like_gap_never_back_to_back(paced):
    await _as_a_visit(("a.sysb.test", "a"), ("a.sysb.test", "a"))
    paced.slept.clear()
    before = paced.clock[0]
    await _as_a_visit(("b.sysb.test", "b"))
    waited = paced.clock[0] - before
    low, high = natural.BOARD_GAP_SECONDS
    assert low - 1e-6 <= waited <= high + 1e-6, "the next board is never asked in a few seconds"
    assert waited > groups.OWN_BACKEND_FLOOR * 2


async def test_two_reads_of_one_employers_board_keep_the_groups_ordinary_gap(paced):
    await _as_a_visit(("a.sysb.test", "a"))
    paced.slept.clear()
    await _as_a_visit(("a.sysb.test", "a"))
    assert groups.OWN_BACKEND_FLOOR - 1e-9 <= sum(paced.slept) < groups.OWN_BACKEND_FLOOR + 1.0


async def test_a_read_that_is_not_the_nights_or_the_code_workers_waits_only_the_groups_pace(paced):
    """Go and an owner's one-off try are no visit: no start spread and no board gap (as before)."""
    for host, site in (("a.sysb.test", "a"), ("b.sysb.test", "b")):
        async with groups.site_turn("system:sysb", site, groups.SINGLE):
            await groups.pace_wait(host, 1.0)
    assert sum(paced.slept) == pytest.approx(groups.OWN_BACKEND_FLOOR)
    with groups.one_off():
        token = groups.nightly()  # even a one-off try the night's task makes is no visit
        try:
            async with groups.site_turn("system:sysb", "c", groups.SINGLE):
                await groups.pace_wait("c.sysb.test", 1.0)
        finally:
            groups._NIGHTLY.reset(token)
    assert sum(paced.slept) == pytest.approx(2 * groups.OWN_BACKEND_FLOOR)


async def test_a_site_own_slower_pace_is_never_undercut_by_the_board_gap(paced):
    await _as_a_visit(("a.sysb.test", "a"))
    paced.slept.clear()
    token = groups.nightly()
    try:
        async with groups.site_turn("system:sysb", "b", groups.SINGLE):
            await groups.pace_wait("b.sysb.test", 200.0, held=True)
    finally:
        groups._NIGHTLY.reset(token)
    assert sum(paced.slept) >= 200.0 - 1e-6


async def test_the_nights_own_start_offset_is_not_spread_a_second_time(paced, monkeypatch):
    night = groups.Night("n", window_seconds=None)
    monkeypatch.setattr(groups, "ACTIVE", night)
    async with night.turn("system:sysb", "a"):
        paced.slept.clear()
        await groups.pace_wait("a.sysb.test", 1.0)
    assert sum(paced.slept) == 0.0


# --- a restart keeps the night's plan (found 2026-12-01, night diagnosis: a calm job system read nothing from 03:43 to
# 07:00 across two restarts) ----------------------------------------------------------------------------------------


async def _block_moment(into_hours: float):
    """A moment `into_hours` after the start of the first ticked block of the default grids, and that block's length."""
    from app.jobsearch.profile import store as profile_store
    from app.jobsearch.work import hours

    async with db.session_factory()() as session:
        settings = (await profile_store.current(session, OWNER)).settings
    first = hours.next_ticked(settings, hours.DAY, datetime(2026, 12, 1, 0, 0, tzinfo=UTC))
    return first + timedelta(hours=into_hours), (hours.block_ends(settings, hours.DAY, first) - first).total_seconds()


async def test_a_restart_late_in_the_block_gives_a_started_calm_group_no_new_start_offset(js, systems, monkeypatch):
    monkeypatch.setattr(groups, "is_calm", lambda g: g == "system:sysa")
    at, length = await _block_moment(3.0)
    clock = [1000.0]
    monkeypatch.setattr(groups, "now", lambda: clock[0])
    slept = []

    async def sleep(seconds):
        slept.append(seconds)

    monkeypatch.setattr(groups, "sleep", sleep)
    groups._NIGHTS.clear()  # the restart: the process's memory of the night is gone
    async with db.session_factory()() as session:
        night = await groups.begin(session, OWNER, at, ["system:sysa"])
    async with night.turn("system:sysa"):
        pass
    assert slept == [], "three hours into the block, past any start offset (at most a third of it): no new wait"
    assert length >= 6 * 3600


async def test_a_calm_groups_start_offset_is_not_slept_while_holding_its_lease(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(groups, "now", lambda: clock[0])
    monkeypatch.setattr(groups, "is_calm", lambda g: True)
    held = []

    async def sleep(seconds):
        held.append(groups._lease("system:sysa").site)

    monkeypatch.setattr(groups, "sleep", sleep)
    night = groups.Night("2026-12-01", window_seconds=21600)
    async with night.turn("system:sysa", "site-a"):
        pass
    assert held == [None], "the wait for the start is over before the group's lease is taken"


async def test_a_restart_keeps_the_larger_request_count_of_the_night(js, systems):
    at, _ = await _block_moment(3.0)
    async with db.session_factory()() as session:
        session.add(ReadGroup(owner=OWNER, group_key="system:sysa", last_requests=120))
        await session.commit()
    groups._NIGHTS.clear()
    async with db.session_factory()() as session:
        night = await groups.begin(session, OWNER, at, ["system:sysa"])
        night.pacer("system:sysa").done = 7  # what the restarted process has made so far
        await night.save_requests(session, OWNER)
        await session.commit()
    async with db.session_factory()() as session:
        row = await session.scalar(select(ReadGroup).where(ReadGroup.owner == OWNER))
    assert row.last_requests == 120, "a restart does not shrink the next night's plan"


def test_one_host_key_is_shared_by_groups_stops_and_the_registry():
    """A host with capitals, `www.` and a trailing dot is one key everywhere (PRD 28.17: one host key)."""
    from app.jobsearch.fetch import host_stops

    host = "WWW.A.Example.Test."
    assert groups.key_of(host) == host_stops.key_of(host) == registry.key_of(host) == "a.example.test"
    assert host_stops.stop_key(host) == host_stops.stop_key("a.example.test")
    assert groups.key_of(None) == host_stops.key_of(None) == registry.key_of(None) == ""


def _owner_clock(monkeypatch, at):
    """`groups.datetime.now` answers `at`; the owner's zone is Eastern."""
    from app import timeutil

    class Fixed(datetime):
        @classmethod
        def now(cls, tz=None):
            return at.astimezone(tz) if tz else at

    monkeypatch.setattr(groups, "datetime", Fixed)
    monkeypatch.setattr(timeutil, "_chosen_zone", "America/New_York")
    monkeypatch.setattr(groups, "ACTIVE", None)


def test_night_key_is_the_owners_calendar_day(monkeypatch):
    from app import timeutil

    monkeypatch.setattr(timeutil, "_chosen_zone", "America/New_York")
    evening = datetime(2026, 12, 6, 1, 0, tzinfo=UTC)  # 20:00 on the 5th, Eastern
    assert groups.night_key(evening) == "2026-12-05"


def test_the_fallback_order_of_an_evening_read_is_the_order_the_day_began_with(monkeypatch):
    """A read begun at 20:00 owner time (already the next UTC date) gets the draw of the owner's day."""
    evening = datetime(2026, 12, 6, 1, 0, tzinfo=UTC)
    _owner_clock(monkeypatch, evening)
    began = groups.Night("2026-12-05")
    began.day = datetime(2026, 12, 5).date()
    monkeypatch.setattr(groups, "ACTIVE", began)
    sites = [f"s{i}" for i in range(12)]
    assert groups.sites_in_order(None, "g", sites) == began.order("g", sites)
    monkeypatch.setattr(groups, "ACTIVE", None)
    assert groups.sites_in_order(None, "g", sites) == groups.Night("2026-12-05").order("g", sites)


def test_a_night_begun_on_an_earlier_owner_day_is_not_used_today(monkeypatch):
    noon = datetime(2026, 12, 6, 17, 0, tzinfo=UTC)
    _owner_clock(monkeypatch, noon)
    old = groups.Night("2026-12-04")
    old.day = datetime(2026, 12, 4).date()
    monkeypatch.setattr(groups, "ACTIVE", old)
    sites = [f"s{i}" for i in range(12)]
    assert groups.sites_in_order(None, "g", sites) == groups.Night("2026-12-06").order("g", sites)
    assert groups.sites_in_order(None, "g", sites) != old.order("g", sites)
