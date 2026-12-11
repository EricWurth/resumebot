"""The cross-door pace of a night: plain requests and page-browser tabs of one site take turns (audit browser-07, PRD
28.5b; `fetch/host_clock.py`). The app's own `polite.Fetcher` (over the harness's fake internet) and its own
`SharedBrowser.tab` (over the harness's fake driver) read one made-up host through a ticked block of virtual time, and
the rules are read off the ledger and the tabs' own open times. Nothing sleeps, nothing leaves the process.

Assertion (c) is what `SharedBrowser.tab` can show: the tab path adds no wait beyond the browser-wide 5 to 12 second gap
between loads. The 45 to 150 second page gap and the breaks of 3 to 8 minutes are `page_turn`'s (the database, outside
`SharedBrowser.tab`) and stay pinned by `test_natural_pace.py`; here `page_turn` must stay unasked.

Every scenario is played once, in one virtual run (`played`): a run costs about a second of real time, the sweep of the
app's modules, so seven runs would cost the file seven."""

import asyncio
import contextlib
import functools
import random
from collections.abc import Iterator
from dataclasses import dataclass, field
from types import SimpleNamespace

import pytest

from app.jobsearch import adapters
from app.jobsearch.browser import items
from app.jobsearch.fetch import host_clock, polite, traffic
from app.jobsearch.fetch.groups import PUBLIC_API_FLOOR
from app.sites import added, registry
from app.sites.added import Added

from ._clock import run_virtual
from ._fakenet import FakeNet, Rule
from ._fakepage import FakePages
from ._ledger import Ledger, Row

HOST = "jobs.alpha.example.test"
CALM_ONE, CALM_TWO = "t1.sysa.example.test", "t2.sysa.example.test"
FLOOR = 5.0  # the least page gap: browser.pace.PAGE_GAP is (5, 12)
MOST = 12.0
SLACK = 1e-3


@dataclass
class Env:
    """What a scenario's body is handed: the real fetcher, the real shared browser (fake driver), the virtual clock, the
    ledger, and the open times of every tab (`start`, `end`) as the body of `tab` saw them."""

    fetch: polite.Fetcher
    browser: object
    clock: object
    ledger: Ledger
    tabs: list[tuple[float, float]] = field(default_factory=list)

    async def feed(self, host: str = HOST, path: str = "/jobs"):
        return await self.fetch.get(f"https://{host}{path}")

    async def load(self, *paths: str, host: str = HOST, hold: float = 0.0) -> None:
        """One tab of `host`: every path loaded in it, the tab held `hold` seconds more."""
        async with self.browser.tab(host) as (_driver, tab):  # type: ignore[attr-defined]
            start = self.clock.t  # type: ignore[attr-defined]
            for path in paths:
                await tab.go(f"https://{host}{path}")
            if hold:
                await asyncio.sleep(hold)
            self.tabs.append((start, self.clock.t))  # type: ignore[attr-defined]


async def play(body, rules: tuple[Rule, ...] = ()):
    """Run `body(env)` with the real fetcher and shared browser (fake driver) on the virtual clock of the run it is
    called in, and give back the env and what the body returned."""
    ledger = Ledger()
    clock = asyncio.get_running_loop().clock  # type: ignore[attr-defined]  # the virtual loop's
    net = FakeNet(ledger, rules, clock)
    pages = FakePages(ledger, net, clock)
    random.seed(11)
    polite.RNG.seed(11)  # the pace's own generator: a plain request's wait is drawn from it
    host_clock.reset()
    polite._HOST_PACE.clear()
    env = Env(net.make(), pages.browser(), clock, ledger)
    try:
        return env, await body(env)
    finally:
        host_clock.reset()
        polite._HOST_PACE.clear()
        await pages.browser().close()  # the sampler and the idle timer of a browser that ran
        await traffic.stop_meter()  # the meter's window task is of this run's loop: not left for the next night's stop


async def interleaved(env: Env) -> None:
    """One ticked block's traffic on one host: a feed request, a page load, a posting-page read, another feed request,
    a description read, and a last page load."""
    await env.feed()
    await env.load("/jobs")
    await env.load("/jobs/1")
    await env.feed()
    await env.feed(path="/jobs/1")
    await env.load("/jobs/2")


async def two(env: Env) -> None:
    await env.feed()
    await env.feed()


async def mixed(env: Env) -> None:
    await env.feed()
    await env.feed()
    await env.load("/jobs")
    await env.feed()
    await env.feed()


async def four_tabs(env: Env) -> None:
    for n in range(4):
        await env.load(f"/jobs/{n}")


async def added_host(env: Env) -> None:
    await env.feed()
    await env.load("/jobs")
    await env.feed()
    await env.load("/jobs/1")
    await env.feed(path="/jobs/1")


async def calm_system(env: Env) -> None:
    await env.feed(CALM_ONE)
    await env.load("/jobs", host=CALM_TWO)
    await env.feed(CALM_ONE, "/jobs/1")
    await env.load("/jobs/1", host=CALM_TWO)


@contextlib.contextmanager
def a_calm_job_system() -> Iterator[None]:
    """Two hosts of one made-up calm job system (as `test_one_site_at_a_time` makes one)."""
    boards = {"sysa.example.test": SimpleNamespace(key="sysa", kind="job_system", public_api=True)}

    def for_host(host):
        host = (host or "").lower()
        return next((r for d, r in boards.items() if host == d or host.endswith("." + d)), None)

    real = registry.current()

    class Stand:
        runbooks = list(boards.values())

        def __getattr__(self, name):
            return getattr(real, name)

    saved = (registry.for_host, registry.current, dict(adapters.ADAPTERS))
    registry.for_host, registry.current = for_host, Stand  # type: ignore[assignment]
    adapters.ADAPTERS["sysa"] = SimpleNamespace(calm=True, page_only=False)  # type: ignore[assignment]
    try:
        yield
    finally:
        registry.for_host, registry.current = saved[0], saved[1]
        adapters.ADAPTERS.clear()
        adapters.ADAPTERS.update(saved[2])


@functools.cache
def played() -> dict[str, tuple[Env, object]]:
    """Every scenario, played once in one virtual run. `asked` holds what `page_turn` was asked for (nothing)."""
    asked: list[str] = []

    async def spy(*args, **kwargs):
        asked.append("page_turn")

    async def main(_clock):
        out: dict[str, tuple[Env, object]] = {}
        for name, body in (("interleaved", interleaved), ("tabs", four_tabs), ("two", two), ("mixed", mixed)):
            out[name] = await play(body)
        added.replace({HOST: Added(pace_seconds=120.0)})
        try:
            out["added"] = await play(added_host)
        finally:
            added.replace({})
        with a_calm_job_system():
            out["calm"] = await play(calm_system)
        out["asked"] = (out["two"][0], asked)
        return out

    real, items.page_turn = items.page_turn, spy
    try:
        return run_virtual(main)
    finally:
        items.page_turn = real


def plain_rows(env: Env, host: str = HOST) -> list[Row]:
    return sorted((r for r in env.ledger.rows if r.via == "plain" and r.scope == host), key=lambda r: r.t)


def page_rows(env: Env, host: str = HOST) -> list[Row]:
    return sorted((r for r in env.ledger.rows if r.via == "page" and r.scope == host), key=lambda r: r.t)


def cross_gaps(env: Env, host: str = HOST) -> list[tuple[float, str]]:
    """Every gap from the end of one door's last reach (a plain request's end, a tab's close) to the start of the other
    door's next (a plain request's start, a tab's first load), with a label."""
    reaches: list[tuple[float, float, str]] = [(r.t, r.t + r.dur, "plain") for r in plain_rows(env, host)]
    reaches += [(a, b, "page") for a, b in env.tabs]
    reaches.sort()
    out = []
    for (_s1, e1, d1), (s2, _e2, d2) in zip(reaches, reaches[1:], strict=False):
        if d1 != d2:
            out.append((s2 - e1, f"{d1} then {d2} at t={s2:.1f}"))
    return out


def test_a_plain_request_never_begins_in_a_tab_and_no_two_doors_overlap():
    """(a)"""
    env, _ = played()["interleaved"]
    assert env.tabs and plain_rows(env)
    for row in plain_rows(env):
        for start, end in env.tabs:
            begins_inside = start - SLACK < row.t < end + SLACK
            runs_into = row.t < start and row.t + row.dur > start + SLACK
            assert not (begins_inside or runs_into), (
                f"plain request at t={row.t:.1f} (to {row.t + row.dur:.1f}) against a tab open {start:.1f}-{end:.1f}")
    for page in page_rows(env):
        for plain in plain_rows(env):
            assert page.t + page.dur <= plain.t + SLACK or plain.t + plain.dur <= page.t + SLACK


def test_the_two_doors_keep_the_site_floor_or_five_seconds_apart():
    """(b) The example host has no pace of its own, so the gap is the page gap's least, 5 seconds."""
    env, _ = played()["interleaved"]
    gaps = cross_gaps(env)
    assert len(gaps) >= 3, gaps
    assert min(g for g, _ in gaps) >= FLOOR - SLACK, gaps


def test_the_tab_path_adds_no_wait_beyond_the_browsers_load_gap():
    """(c) Tabs asked for back to back, with no plain request about: one gap between loads, 5 to 12 seconds, and
    nothing more (no 45 to 150 s page gap, no break); the database's page_turn is never asked."""
    env, _ = played()["tabs"]
    starts = [s for s, _e in env.tabs]
    steps = [b - a for a, b in zip(starts, starts[1:], strict=False)]
    assert len(steps) == 3
    assert all(FLOOR - SLACK <= s <= MOST + SLACK for s in steps), steps
    assert played()["asked"][1] == [], "page_turn was asked for"


def test_plain_requests_keep_their_own_pace_whatever_the_tabs_did():
    """(d) The first two plain requests are the same seconds apart as in a night with no tab at all; the pair after a
    tab keep the host's own pace (the tab's wait is the other door's, not the plain pace's)."""
    alone, both = played()["two"][0], played()["mixed"][0]
    a, b = plain_rows(alone), plain_rows(both)
    first_alone = a[1].t - a[0].t
    assert b[1].t - b[0].t == pytest.approx(first_alone)
    after = [r for r in b if r.t > both.tabs[0][1]]
    assert len(after) >= 2
    assert after[-1].t - after[-2].t == pytest.approx(first_alone, abs=MOST)


def test_an_added_host_with_a_120_second_pace_sees_neither_door_begin_sooner_than_120_seconds_after_the_other_ends():
    """(e) Fails without the cross-door turn: a tab's own gap is 5 to 12 seconds, a plain request's pace is its own."""
    env, _ = played()["added"]
    gaps = cross_gaps(env)
    assert len(gaps) >= 4, gaps
    assert min(g for g, _ in gaps) >= 120.0 - SLACK, gaps


def test_a_calm_job_systems_two_hosts_one_read_by_page_and_one_plain_never_overlap():
    """A calm system's tenants share one key: a tab of one and a plain request of the other take turns too."""
    env, _ = played()["calm"]
    plains = [r for r in env.ledger.rows if r.via == "plain"]
    assert plains and env.tabs
    reaches = sorted([(r.t, r.t + r.dur, "plain") for r in plains] + [(a, b, "page") for a, b in env.tabs])
    floor = max(FLOOR, PUBLIC_API_FLOOR)
    for (_s1, e1, d1), (s2, _e2, d2) in zip(reaches, reaches[1:], strict=False):
        assert s2 >= e1 - SLACK, "two doors of one calm system overlapped"
        if d1 != d2:
            assert s2 - e1 >= floor - SLACK
