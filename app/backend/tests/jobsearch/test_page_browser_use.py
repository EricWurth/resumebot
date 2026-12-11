"""The page browser's use by caller (docs/PRD.md 28.8c, 28.19; the 2.51.0 measures): every tab is counted in the day's
tally under `pb:<caller>:<name>`, and the careers-page look counts what came of each look. Fakes only: no browser."""

import asyncio
import contextlib
from types import SimpleNamespace

import pytest

from app import db
from app.jobsearch.browser import camoufox, use
from app.jobsearch.employers import core as employers
from app.jobsearch.employers import resolve
from app.jobsearch.missions import catch_up
from app.jobsearch.research import employer as research_employer
from app.jobsearch.work import day_tally, hours
from tests.jobsearch.example_world import FEEDSYS, example_world  # noqa: F401
from tests.support import OWNER

pytestmark = pytest.mark.usefixtures("example_world")
CAREERS = "https://careers.acme.example/jobs"


@pytest.fixture(autouse=True)
def _tally():
    day_tally.reset()
    yield
    day_tally.reset()


def _sums() -> dict[str, float]:
    return dict(day_tally._sums.get(hours.day_of(), {}))


class _Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def _shared(clock: _Clock, wait: float = 2.0) -> camoufox.SharedBrowser:
    """A shared browser whose real tab is a stub that moves the injected clock by `wait` before it opens."""
    shared = camoufox.SharedBrowser()
    shared.clock = clock

    @contextlib.asynccontextmanager
    async def fake(host):
        clock.advance(wait)
        yield object(), object()

    shared._tab = fake
    return shared


async def test_a_tab_books_its_wait_and_busy_seconds_to_the_caller_that_asked():
    clock = _Clock()
    shared = _shared(clock)
    with use.by("research"):
        async with shared.tab("x.example"):
            clock.advance(7.0)
    assert _sums() == {"pb:research:tabs": 1, "pb:research:wait_s": 2.0, "pb:research:busy_s": 7.0}


async def test_a_tab_with_no_caller_set_is_other():
    async with _shared(_Clock()).tab("x.example"):
        pass
    assert _sums()["pb:other:tabs"] == 1


async def test_a_failing_tab_adds_failed_and_a_cut_one_adds_cut():
    shared = _shared(_Clock())

    async def slow():
        async with shared.tab("x.example"):
            await asyncio.sleep(10)

    with use.by("catch_up"):
        with pytest.raises(RuntimeError):
            async with shared.tab("x.example"):
                raise RuntimeError("the page died")
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(0.05):
                await slow()
    got = _sums()
    assert got["pb:catch_up:failed"] == 1 and got["pb:catch_up:cut"] == 1 and got["pb:catch_up:tabs"] == 2


async def test_a_tab_that_never_opened_counts_its_wait_and_fails():
    clock = _Clock()
    shared = camoufox.SharedBrowser()
    shared.clock = clock

    @contextlib.asynccontextmanager
    async def never(host):
        clock.advance(5.0)
        raise camoufox.bc.BrowserUnavailable("no tab")
        yield  # pragma: no cover

    shared._tab = never
    with use.by("session"), pytest.raises(camoufox.bc.BrowserUnavailable):
        async with shared.tab("x.example"):
            pass
    assert _sums() == {"pb:session:tabs": 1, "pb:session:wait_s": 5.0, "pb:session:busy_s": 0.0,
                       "pb:session:failed": 1}


def test_a_note_never_raises_and_an_unknown_caller_is_other(monkeypatch):
    with use.by("somebody"):
        assert use.CALLER.get() == "other"
    monkeypatch.setattr(day_tally, "add", lambda *a, **k: 1 / 0)
    use.note("looks")  # returns quietly


class _Driver:
    def __init__(self, pages):
        self.pages, self.opened = pages, []

    async def navigate(self, tab, url):
        self.opened.append(url)
        if "dead" in url:
            raise camoufox.bc.BrowserUnavailable("a page of the page browser would not load")
        if "stall" in url:
            await asyncio.Event().wait()
        _html, calls = self.pages.get(url, ("<html>nothing</html>", []))
        return camoufox.Navigated(200, url, [camoufox.Answer(200, c, "xhr") for c in calls])

    async def scroll(self, tab, fraction, rng=None):
        return True

    async def evaluate(self, tab, expression):
        return self.pages.get(self.opened[-1], ("<html>nothing</html>", []))[0]


@pytest.fixture
def browser(monkeypatch):
    pages = {CAREERS: ("<html>Open roles</html>", ["https://boards-api.feedsys.test/v1/boards/acme/jobs"])}
    shared = camoufox.SharedBrowser()
    driver = _Driver(pages)

    @contextlib.asynccontextmanager
    async def fake(host):
        yield driver, object()

    shared._tab = fake
    monkeypatch.setattr(camoufox, "shared", lambda: shared)
    monkeypatch.setattr(camoufox, "installed", lambda: True)
    from app.jobsearch.fetch import light_check

    async def after(fetcher, url):
        return light_check.Verdict(light_check.DOWN)

    monkeypatch.setattr(light_check, "after", after)

    async def noop(*a, **k):
        return {}

    for name in ("from_links", "complete_boards", "from_pages", "find_by_search"):
        monkeypatch.setattr(resolve, name, noop)
    from app.sites import where

    monkeypatch.setattr(where, "seed_employer_sites", noop)
    return SimpleNamespace(pages=pages)


async def _employer(session, name, careers):
    e = await employers.find_or_make(session, OWNER, name)
    e.careers_url = careers
    return e


async def test_a_research_look_that_finds_a_system_books_looks_and_found_under_research(js, browser):
    async with db.session_factory()() as session:
        e = await _employer(session, "Acme Works", CAREERS)
        got = await research_employer.find_board(session, OWNER, e)
        assert got["found"] is True and e.ats == FEEDSYS
    sums = _sums()
    assert sums["pb:research:looks"] == 1 and sums["pb:research:found"] == 1
    assert sums["pb:research:look_s"] >= 0 and sums["pb:research:tabs"] == 1


async def test_a_catch_up_pass_books_each_looks_outcome_under_catch_up(js, browser, monkeypatch):
    monkeypatch.setattr(resolve, "PAGE_SECONDS", 0.1)
    async with db.session_factory()() as session:
        rows = [await _employer(session, "Aaa Dead", "https://careers.dead.example/jobs"),
                await _employer(session, "Bbb Good", CAREERS),
                await _employer(session, "Ccc Stalled", "https://careers.stall.example/jobs")]
        st = {"boards": {"looked": [], "before": []}, "employers": []}

        async def entry(s, data):
            return SimpleNamespace(owner=OWNER)

        async def unknown(s, state):
            return rows

        async def found(s, state):
            return 0

        monkeypatch.setattr(catch_up, "_entry", entry)
        monkeypatch.setattr(catch_up, "state_of", lambda e: st)
        monkeypatch.setattr(catch_up, "_unknown", unknown)
        monkeypatch.setattr(catch_up, "_found", found)
        monkeypatch.setattr(catch_up, "save", lambda e, s, **k: None)
        await catch_up.action_boards(session, None, {})
    sums = _sums()
    assert (sums["pb:catch_up:looks"], sums["pb:catch_up:would_not_load"], sums["pb:catch_up:let_go"]) == (1, 2, 1)
    # 2.58.4 (PRD 28.2a): the stalled page is also a page that would not load (was 1), so the pass goes on past it
    assert not any(k.startswith("pb:research:") for k in sums)


async def test_a_tab_the_app_itself_refuses_is_counted_held_and_not_failed():
    from app.jobsearch.browser import code as browser_code

    shared = camoufox.SharedBrowser()
    shared.clock = _Clock()

    @contextlib.asynccontextmanager
    async def refused(host):
        raise browser_code.DrainHeld("the page browser is waiting to start again")
        yield  # pragma: no cover

    shared._tab = refused
    with use.by("night_read"), pytest.raises(browser_code.MemoryHeld):
        async with shared.tab("x.example"):
            pass
    got = _sums()
    assert got["pb:night_read:held"] == 1 and "pb:night_read:failed" not in got
    from app.jobsearch.missions import measures

    figures = measures.page_browser_by_caller(got)["night_read"]
    assert figures["held"] == 1 and figures["failed"] == 0


async def test_a_hold_that_got_no_tab_counts_no_tab_and_no_busy_time_but_keeps_its_wait():
    from app.jobsearch.browser import code as browser_code

    clock = _Clock()
    shared = camoufox.SharedBrowser()
    shared.clock = clock

    @contextlib.asynccontextmanager
    async def refused(host):
        clock.advance(3.0)
        raise browser_code.ConnectionDown("the connection looks down")
        yield  # pragma: no cover

    shared._tab = refused
    with use.by("night_read"), pytest.raises(browser_code.Held):
        async with shared.tab("x.example"):
            pass
    assert _sums() == {"pb:night_read:wait_s": 3.0, "pb:night_read:held": 1}


async def test_a_lease_that_is_held_is_counted_held_not_failed():
    from app.jobsearch.browser import code as browser_code

    shared = camoufox.SharedBrowser()
    shared.clock = _Clock()

    @contextlib.asynccontextmanager
    async def refused(host):
        raise browser_code.LeaseHeld("another site holds the lease")
        yield  # pragma: no cover

    shared._tab = refused
    with use.by("night_read"), pytest.raises(browser_code.LeaseHeld):
        async with shared.tab("x.example"):
            pass
    got = _sums()
    assert got["pb:night_read:held"] == 1 and "pb:night_read:failed" not in got and "pb:night_read:tabs" not in got


async def test_a_tab_whose_page_would_not_load_is_load_failed_and_other_errors_stay_failed():
    from app.jobsearch.missions import measures

    shared = _shared(_Clock())
    with use.by("research"):
        with pytest.raises(camoufox.PageWouldNotLoad):
            async with shared.tab("x.example"):
                raise camoufox.PageWouldNotLoad("a page of the page browser would not load: Page.goto: Timeout")
        with pytest.raises(RuntimeError):
            async with shared.tab("x.example"):
                raise RuntimeError("the read broke")
    got = _sums()
    assert got["pb:research:load_failed"] == 1 and got["pb:research:failed"] == 1 and got["pb:research:tabs"] == 2
    figures = measures.page_browser_by_caller(got)["research"]
    assert figures["load_failed"] == 1 and figures["failed"] == 1 and figures["held"] == 0
