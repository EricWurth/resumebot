"""The look at an employer's careers page (docs/PRD.md 28.2a): the page is opened in the shared Camoufox (a fake here,
with no live browser) and the job system its links, frames and network calls show is the employer's, ahead of the guess
by name. A look is made once. The guess by name takes no empty board, and no unnamed board that holds no posting of the
employer's. Made-up hosts only."""

import asyncio
import contextlib
import logging
from types import SimpleNamespace

import pytest

from app import db
from app import settings as app_settings
from app.jobsearch.adapters import Listing
from app.jobsearch.browser import camoufox
from app.jobsearch.employers import core as employers
from app.jobsearch.employers import resolve
from app.jobsearch.fetch import host_stops
from app.jobsearch.states import FetchKind
from tests.jobsearch.example_world import FEEDSYS, SLUGSYS, example_world  # noqa: F401
from tests.support import OWNER

pytestmark = pytest.mark.usefixtures("example_world")
CAREERS = "https://careers.acme.example/jobs"


class _Driver:
    statuses: dict = {}

    def __init__(self, pages: dict, opened: list[str]) -> None:
        self.pages, self.opened = pages, opened

    async def navigate(self, tab, url):
        self.opened.append(url)
        html, calls = self.pages.get(url, ("<html>nothing here</html>", []))
        return camoufox.Navigated(self.statuses.get(url, 200), url, [camoufox.Answer(200, c, "xhr") for c in calls])

    async def scroll(self, tab, fraction, rng=None):
        return True

    async def evaluate(self, tab, expression):
        return self.pages.get(self.opened[-1], ("<html>nothing here</html>", []))[0]


@pytest.fixture
def browser(monkeypatch):
    """A page browser that holds `pages` ({address: (html, addresses its network calls went to)}) and says which
    addresses it was asked to open."""
    pages: dict = {}
    opened: list[str] = []

    class Shared:
        @contextlib.asynccontextmanager
        async def tab(self, host):
            yield _Driver(pages, opened), object()

    monkeypatch.setattr(camoufox, "shared", lambda: Shared())
    monkeypatch.setattr(camoufox, "installed", lambda: True)
    _Driver.statuses = {}
    return SimpleNamespace(pages=pages, opened=opened, statuses=_Driver.statuses)


async def _employer(session, name="Acme Works", careers=CAREERS):
    e = await employers.find_or_make(session, OWNER, name)
    e.careers_url = careers
    return e


async def test_a_network_call_to_a_job_systems_host_sets_the_system(js, browser):
    browser.pages[CAREERS] = ("<html>Open roles</html>", ["https://boards-api.feedsys.test/v1/boards/acme/jobs"])
    async with db.session_factory()() as session:
        e = await _employer(session)
        assert await resolve.look(session, OWNER) == {"looked": 1, "found": {FEEDSYS: 1}}
        assert (e.ats, e.board["slug"], e.ats_found_by) == (FEEDSYS, "acme", "look")
        seen = e.sources[resolve.LOOK]
        assert seen["found"] and seen["careers_url"] == CAREERS
        assert seen["seen"]["host"] == "boards-api.feedsys.test" and seen["seen"]["path"] == "/v1/boards/acme/jobs"


async def test_a_link_or_frame_to_a_board_sets_the_system(js, browser):
    browser.pages[CAREERS] = ('<a href="https://jobs.slugsys.test/acme">Jobs</a>', [])
    async with db.session_factory()() as session:
        e = await _employer(session)
        await resolve.look(session, OWNER)
        assert (e.ats, e.board["slug"], e.ats_found_by) == (SLUGSYS, "acme", "look")
        assert e.sources[resolve.LOOK]["seen"]["url"] == "https://jobs.slugsys.test/acme"


async def test_the_look_beats_a_guess_by_name(js, browser):
    browser.pages[CAREERS] = ('<iframe src="https://jobs.slugsys.test/acme"></iframe>', [])
    async with db.session_factory()() as session:
        e = await _employer(session)
        resolve.take(e, FEEDSYS, {"slug": "acmeworks", "confirmed": False}, "probe")
        await resolve.look(session, OWNER)
        assert (e.ats, e.board["slug"], e.ats_found_by) == (SLUGSYS, "acme", "look")


async def test_a_system_the_owner_set_is_never_looked_at_or_changed(js, browser):
    browser.pages[CAREERS] = ('<a href="https://jobs.slugsys.test/acme">Jobs</a>', [])
    async with db.session_factory()() as session:
        e = await _employer(session)
        resolve.take(e, FEEDSYS, {"slug": "mine"}, "owner")
        assert (await resolve.look(session, OWNER))["looked"] == 0
        assert (e.ats, e.board["slug"], e.ats_found_by) == (FEEDSYS, "mine", "owner") and not browser.opened


async def test_an_employer_already_looked_at_is_not_looked_at_again_found_or_not(js, browser):
    browser.pages["https://careers.found.example/jobs"] = ('<a href="https://jobs.slugsys.test/found">x</a>', [])
    async with db.session_factory()() as session:
        found = await _employer(session, "Found Co", "https://careers.found.example/jobs")
        nothing = await _employer(session, "Nothing Co", "https://careers.nothing.example/jobs")
        await resolve.look(session, OWNER)
        assert sorted(browser.opened) == ["https://careers.found.example/jobs", "https://careers.nothing.example/jobs"]
        assert found.ats == SLUGSYS and nothing.ats is None and nothing.sources[resolve.LOOK]["found"] is False
        await resolve.look(session, OWNER)
        assert len(browser.opened) == 2, "found or not, the page is not loaded a second night"
        nothing.careers_url = "https://careers.nothing.example/open-roles"  # its careers address changed
        await resolve.look(session, OWNER)
        assert browser.opened[-1] == "https://careers.nothing.example/open-roles" and len(browser.opened) == 3


async def test_a_board_let_go_gets_one_new_look(js, browser):
    browser.pages[CAREERS] = ('<a href="https://jobs.slugsys.test/acme">Jobs</a>', [])
    async with db.session_factory()() as session:
        e = await _employer(session)
        await resolve.look(session, OWNER)
        assert e.ats == SLUGSYS and len(browser.opened) == 1
        resolve.forget(e, "the board is gone")
        assert e.ats is None and resolve.LOOK not in e.sources
        browser.pages[CAREERS] = ('<a href="https://boards-api.feedsys.test/v1/boards/acme2/jobs">x</a>', [])
        await resolve.look(session, OWNER)
        assert len(browser.opened) == 2 and e.ats == FEEDSYS and e.board["slug"] == "acme2"
        await resolve.look(session, OWNER)
        assert len(browser.opened) == 2, "one new look, not one a night"


async def test_a_stopped_host_or_one_kept_for_its_own_browser_is_not_loaded(js, browser, monkeypatch):
    async with db.session_factory()() as session:
        stopped = await _employer(session, "Stopped Co", "https://careers.stopped.example/jobs")
        monkeypatch.setattr(host_stops, "stopped_reason",
                            lambda host, now=None: "stopped" if "stopped" in host else None)
        monkeypatch.setattr(registry_current(), "own_browser", lambda a: "own" in a)
        own = await _employer(session, "Own Co", "https://careers.own.example/jobs")
        await resolve.look(session, OWNER)
        assert browser.opened == []
        assert resolve.LOOK not in (stopped.sources or {}), "a stopped host waits: no look was made"
        assert own.sources[resolve.LOOK]["found"] is False and "own browser" in own.sources[resolve.LOOK]["note"]


async def test_a_careers_page_the_plain_read_was_refused_is_not_opened_in_the_browser(js, browser):
    async with db.session_factory()() as session:
        e = await _employer(session)
        e.fetch_kind = FetchKind.REFUSED
        assert not resolve.awaiting_look(e)
        await resolve.look(session, OWNER)
        assert browser.opened == [] and e.sources[resolve.LOOK]["found"] is False


async def test_a_site_that_is_down_is_looked_at_again_not_marked_looked(js, browser):
    browser.statuses[CAREERS] = 503
    async with db.session_factory()() as session:
        e = await _employer(session)
        assert (await resolve.look(session, OWNER))["looked"] == 0
        assert resolve.LOOK not in (e.sources or {}) and resolve.awaiting_look(e)
        browser.statuses.clear()
        assert (await resolve.look(session, OWNER))["looked"] == 1


async def test_a_page_that_would_not_load_is_marked_and_the_next_employer_is_still_looked_at(
        js, browser, monkeypatch):
    """Found in the 2026-12-01 review (gating-data-02): one dead careers host ended the night's look for every employer
    after it, and was first in line again the next night. Now it is marked, the light check runs, the look goes on."""
    from app.jobsearch.browser import code as bc
    from app.jobsearch.fetch import light_check
    browser.pages["https://careers.zeta.example/jobs"] = ("<html>Open roles</html>", [
        "https://boards-api.feedsys.test/v1/boards/zeta/jobs"])
    real = _Driver.navigate

    async def navigate(self, tab, url):
        if "acme" in url:
            raise bc.BrowserUnavailable("a page of the page browser would not load: net::ERR_NAME_NOT_RESOLVED")
        return await real(self, tab, url)

    checked: list[str] = []

    async def after(fetcher, url):
        checked.append(url)
        return light_check.Verdict(light_check.DOWN)

    monkeypatch.setattr(_Driver, "navigate", navigate)
    monkeypatch.setattr(light_check, "after", after)
    async with db.session_factory()() as session:
        dead = await _employer(session)
        live = await _employer(session, "Zeta Works", "https://careers.zeta.example/jobs")
        assert await resolve.look(session, OWNER) == {"looked": 1, "found": {FEEDSYS: 1}}
        assert checked == [CAREERS]
        assert dead.sources[resolve.LOOK]["found"] is False and "would not load" in dead.sources[resolve.LOOK]["note"]
        assert not resolve.awaiting_look(dead) and live.ats == FEEDSYS


async def test_our_own_line_down_ends_the_look(js, browser, monkeypatch):
    """The light check says our own connection is down: the pass ends, and the employer is not marked."""
    from app.jobsearch.browser import code as bc
    from app.jobsearch.fetch import light_check

    async def navigate(self, tab, url):
        raise bc.BrowserUnavailable("a page of the page browser would not load: timed out")

    async def after(fetcher, url):
        return light_check.Verdict(light_check.OWN)

    monkeypatch.setattr(_Driver, "navigate", navigate)
    monkeypatch.setattr(light_check, "after", after)
    async with db.session_factory()() as session:
        first = await _employer(session)
        zeta = await _employer(session, "Zeta Works", "https://careers.zeta.example/jobs")
        # `ended` is new (2.51.0, PRD 25.14): the catch-up's loop ends on it; the next pass starts it again.
        # `skipped` is new (2.52.0, PRD 28.2a): the employers not looked at, each of them here (old result had none).
        out = await resolve.look(session, OWNER)
        assert out == {"looked": 0, "ended": "line_down", "found": {}, "skipped": out["skipped"]}
        assert set(out["skipped"]) == {first.id, zeta.id}
        assert resolve.LOOK not in (first.sources or {})


async def test_with_no_page_browser_the_guess_by_name_does_not_wait(js, browser, monkeypatch):
    monkeypatch.setattr(camoufox, "installed", lambda: False)
    async with db.session_factory()() as session:
        e = await _employer(session)
        assert not resolve.awaiting_look(e)
        assert await resolve.look(session, OWNER) == {"looked": 0, "found": {}}


def registry_current():
    from app.sites import registry

    return registry.current()


# --- the search for the board ---------------------------------------------------------------------------------------


class _Unnamed:
    """A job system whose feed never names the company."""

    key = "unnamedsys"

    def __init__(self, postings: list[dict]) -> None:
        self.postings, self.probed = postings, 0

    async def read(self, fetch, board):
        return Listing(postings=self.postings)


async def test_the_search_for_the_board_waits_for_the_look_at_a_careers_page(js, monkeypatch):
    from app.jobsearch.fetch import engine_search
    from tests.support import save_settings

    asked: list[str] = []

    async def search(address, query, **kw):
        asked.append(query)
        return []

    monkeypatch.setattr(engine_search, "search", search)
    await save_settings(OWNER, search_engine_url="http://engine.example.test/search")
    async with db.session_factory()() as session:
        e = await _employer(session)
        assert resolve.awaiting_look(e)
        assert (await resolve.find_by_search(session, OWNER))["asked"] == 0 and not asked
        e.sources = {resolve.LOOK: {"careers_url": CAREERS, "found": False}}
        assert not resolve.awaiting_look(e)


def _scroll_hang_browser(monkeypatch, hang_hosts):
    """A page browser whose pages of `hang_hosts` never finish scrolling; returns what it opened and the tabs held."""
    never = asyncio.Event()
    state = {"opened": [], "tabs": 0}

    class Driver:
        async def navigate(self, tab, url):
            state["opened"].append(url)
            return camoufox.Navigated(200, url, [])

        async def scroll(self, tab, fraction, rng=None):
            if any(h in state["opened"][-1] for h in hang_hosts):
                await never.wait()
            return True

        async def evaluate(self, tab, expression):
            return "<html>nothing here</html>"

    class Shared:
        @contextlib.asynccontextmanager
        async def tab(self, host):
            state["tabs"] += 1
            try:
                yield Driver(), object()
            finally:
                state["tabs"] -= 1

    async def line_up(url):
        return False

    monkeypatch.setattr(camoufox, "shared", lambda: Shared())
    monkeypatch.setattr(camoufox, "installed", lambda: True)
    monkeypatch.setattr(resolve, "PAGE_SECONDS", 0.1)
    monkeypatch.setattr(resolve, "_own_line_down", line_up)
    return state


async def test_a_careers_page_that_hangs_while_scrolling_is_marked_and_the_look_goes_on(js, monkeypatch, caplog):
    """Found 2026-12-08 (2.58.4, PRD 28.2a): a page that hung while scrolling ended the whole pass as "the page browser
    is gone". New: a let-go while loading, scrolling or reading one page is that page's failure: the employer is
    marked with a note and the look goes on to the next one, `ended` absent, and the tab is let go."""
    state = _scroll_hang_browser(monkeypatch, ["careers.hang"])
    caplog.set_level(logging.WARNING)
    async with db.session_factory()() as session:
        hung = await _employer(session, "Hang Co", "https://careers.hang.example/jobs")
        fine = await _employer(session, "Fine Co", CAREERS)
        found = await asyncio.wait_for(resolve.look(session, OWNER), 5)
        assert "ended" not in found and "skipped" not in found
        assert hung.sources[resolve.LOOK]["note"].startswith("the page would not load")
        assert resolve.LOOK in fine.sources and CAREERS in state["opened"]
    assert state["tabs"] == 0, "the tab was let go"
    assert any("careers.hang.example" in r.getMessage() and "scrolling the page" in r.getMessage()
               for r in caplog.records)


async def test_two_pages_let_go_in_a_row_end_the_pass_and_both_are_marked(js, monkeypatch):
    """2.58.4: a wedged browser must not cost PAGE_SECONDS per employer: the second let-go with no page answering
    between ends the pass as unavailable. 2.58.5 (PRD 28.2a): the second is marked like the first, so the next pass does
    not start with it again (old: it was left unmarked and tried again first)."""
    _scroll_hang_browser(monkeypatch, ["careers.hang"])
    async with db.session_factory()() as session:
        a = await _employer(session, "Alpha Co", "https://careers.hanga.example/jobs")
        b = await _employer(session, "Bravo Co", "https://careers.hangb.example/jobs")
        found = await asyncio.wait_for(resolve.look(session, OWNER), 5)
        assert found["ended"] == "unavailable"
        assert all(resolve.LOOK in (e.sources or {}) for e in (a, b)) and "skipped" not in found


async def test_a_hang_a_good_page_and_a_hang_goes_on(js, monkeypatch):
    """2.58.4: a page that answers between two let-gos clears the run, so the pass is not ended."""
    _scroll_hang_browser(monkeypatch, ["careers.hang"])
    async with db.session_factory()() as session:
        rows = [await _employer(session, "Alpha Co", "https://careers.hanga.example/jobs"),
                await _employer(session, "Bravo Co", CAREERS),
                await _employer(session, "Charlie Co", "https://careers.hangc.example/jobs")]
        found = await asyncio.wait_for(resolve.look(session, OWNER), 5)
        assert "ended" not in found
        assert all(resolve.LOOK in e.sources for e in rows)


async def test_a_careers_page_that_never_gets_a_tab_lets_go_ends_the_look_and_says_what_it_waited_on(
        js, monkeypatch, caplog):
    """Found in a week of nights (diagnosis F2): a wait for a tab that never came held the whole step for hours. The
    wait is held to `PAGE_SECONDS`, the look ends as with no browser and the log says which host and what it waited on.
    (Until 2.58.4 a hang in the load was this too; now only the wait for the tab is: PRD 28.2a.)"""
    never = asyncio.Event()

    class Shared:
        @contextlib.asynccontextmanager
        async def tab(self, host):
            await never.wait()
            yield None, object()

    monkeypatch.setattr(camoufox, "shared", lambda: Shared())
    monkeypatch.setattr(camoufox, "installed", lambda: True)
    monkeypatch.setattr(resolve, "PAGE_SECONDS", 0.1)
    caplog.set_level(logging.WARNING)
    async with db.session_factory()() as session:
        e = await _employer(session)
        found = await asyncio.wait_for(resolve.look(session, OWNER), 5)
        # `ended` is new (2.51.0, PRD 25.14): the catch-up's loop ends on it; the next pass starts it again.
        # `skipped` is new (2.52.0, PRD 28.2a): the employer not looked at (the old result had no such key).
        assert found == {"looked": 0, "ended": "unavailable", "found": {}, "skipped": [e.id]}, "the look ended"
        assert resolve.LOOK not in (e.sources or {}), "no look was made: the page is tried again another night"
    assert any("careers.acme.example" in r.getMessage() and "asking the page browser for a tab" in r.getMessage()
               for r in caplog.records), "the log names the host and the step it waited on"


async def test_the_last_look_is_stored_when_the_pass_then_fails(js, browser, monkeypatch):
    """Found 2026-12-02: the look of the last employer was only flushed, and lost with the step that failed after it."""
    from app.sites import where

    async def boom(*args, **kwargs):
        raise RuntimeError("database busy")
    monkeypatch.setattr(where, "reaim_sites", boom)
    browser.pages[CAREERS] = ("<html>nothing here</html>", [])
    async with db.session_factory()() as session:
        await _employer(session)
        await session.commit()
        with pytest.raises(RuntimeError, match="busy"):
            await resolve.look(session, OWNER)
        await session.rollback()  # what the step's runner does with the failure
    async with db.session_factory()() as session:
        e = await employers.find_or_make(session, OWNER, "Acme Works")
        assert e.sources[resolve.LOOK]["found"] is False


# --- the natural per-domain gap and the one timing line per look (2.51.0; PRD 28.5b, 28.2a) -------------------------


@pytest.fixture
def waits(monkeypatch):
    """The seconds the look sleeps, recorded (no real wait), and whether a transaction was open at each sleep."""
    from app.jobsearch.browser import code as bc
    slept: list[float] = []
    open_at: list[bool] = []

    async def sleep(seconds):
        slept.append(seconds)
        open_at.append(db.in_transaction())

    monkeypatch.setattr(bc, "sleep", sleep)
    return SimpleNamespace(slept=slept, open_at=open_at)


def _natural(slept):
    return [w for w in slept if w >= 1.5]  # the polite floor between two loads of a host is about a second


async def test_two_careers_pages_of_one_domain_wait_the_natural_gap(js, browser, waits, monkeypatch):
    from datetime import UTC, datetime

    from app.jobsearch.fetch import natural

    # The wait is the domain's next reserved page less the time now: a fixed clock keeps the seconds the first look
    # took (over a second when twelve workers share the machine) from shortening it (found in 3.1.5's whole check).
    fixed = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)

    class _Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return fixed

    monkeypatch.setattr(resolve, "datetime", _Clock)
    async with db.session_factory()() as session:
        await _employer(session)
        await _employer(session, "Zeta Works", "https://jobs.acme.example/zeta")
        await resolve.look(session, OWNER)
    assert len(browser.opened) == 2
    assert _natural(waits.slept) and max(waits.slept) >= natural.GAP_SECONDS[0] - 1  # the seconds left of the gap


async def test_careers_pages_of_distinct_domains_wait_no_natural_gap(js, browser, waits):
    async with db.session_factory()() as session:
        await _employer(session)
        await _employer(session, "Zeta Works", "https://careers.zeta.example/jobs")
        await resolve.look(session, OWNER)
    assert len(browser.opened) == 2 and _natural(waits.slept) == []


async def test_a_break_follows_every_few_pages_of_a_domain(js, browser, waits, monkeypatch):
    from app.jobsearch.fetch import natural
    monkeypatch.setattr(natural, "BREAK_EVERY", (1, 1))
    monkeypatch.setattr(natural, "BREAK_SECONDS", (300.0, 300.0))  # fixed: the wait before the 3rd page is the 2nd's
    # gap (8 s here, conftest) plus the break, so a drawn break near 400 s made the wait pass 400 (3 runs in 40)
    async with db.session_factory()() as session:
        await _employer(session)
        await _employer(session, "Zeta Works", "https://jobs.acme.example/zeta")
        await _employer(session, "Yarrow Works", "https://jobs.acme.example/yarrow")
        await resolve.look(session, OWNER)  # the break is drawn after the second page, so it falls before the third
    assert any(299.0 <= w <= 320.0 for w in waits.slept)


async def test_a_domain_pace_above_the_natural_gap_is_not_undercut(js, browser, waits, monkeypatch):
    from app.sites import registry
    monkeypatch.setattr(registry, "pace_for_domain", lambda domain: 600.0)
    async with db.session_factory()() as session:
        await _employer(session)
        await _employer(session, "Zeta Works", "https://jobs.acme.example/zeta")
        await resolve.look(session, OWNER)
    assert max(waits.slept) >= 599.0


async def test_another_pass_still_waits_for_the_domains_last_page(js, browser, waits):
    async with db.session_factory()() as session:
        await _employer(session)
        await resolve.look(session, OWNER)
        assert _natural(waits.slept) == []
        await _employer(session, "Zeta Works", "https://jobs.acme.example/zeta")
        await resolve.look(session, OWNER)  # a second call: the state is the domain's, not the call's
    assert len(browser.opened) == 2 and _natural(waits.slept)


async def test_no_transaction_is_open_while_the_look_waits(js, browser, waits):
    async with db.session_factory()() as session:
        await _employer(session)
        await _employer(session, "Zeta Works", "https://jobs.acme.example/zeta")
        await resolve.look(session, OWNER)
    assert waits.slept and not any(waits.open_at)


async def test_each_look_logs_one_timing_line_with_its_outcome(js, browser, waits, caplog, monkeypatch):
    monkeypatch.setattr(app_settings.settings, "debug", True)  # the line is a debug-mode line (2026-12-04)
    browser.pages[CAREERS] = ('<a href="https://jobs.slugsys.test/acme">Jobs</a>', [])
    browser.statuses["https://careers.zeta.example/jobs"] = 503
    async with db.session_factory()() as session:
        await _employer(session)
        await _employer(session, "Zeta Works", "https://careers.zeta.example/jobs")
        await _employer(session, "Yarrow Works", "https://careers.yarrow.example/jobs")
        with caplog.at_level(logging.INFO):
            await resolve.look(session, OWNER)
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("employer.look ")]
    assert len(lines) == 3
    outcomes = sorted(ln.split("outcome=")[1].split()[0] for ln in lines)
    assert outcomes == ["found", "none", "not_now"]
    assert all("host=" in ln and "gap_s=" in ln and "load_s=" in ln and "db_s=" in ln for ln in lines)
    assert not any("?" in ln or "Works" in ln for ln in lines)


async def test_no_timing_line_is_logged_when_debug_mode_is_off(js, browser, waits, caplog, monkeypatch):
    monkeypatch.setattr(app_settings.settings, "debug", False)
    browser.pages[CAREERS] = ('<a href="https://jobs.slugsys.test/acme">Jobs</a>', [])
    async with db.session_factory()() as session:
        await _employer(session)
        with caplog.at_level(logging.INFO):
            await resolve.look(session, OWNER)
    assert not [r for r in caplog.records if r.getMessage().startswith("employer.look ")]
