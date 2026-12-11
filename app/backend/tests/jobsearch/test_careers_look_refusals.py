"""The careers-page look and read, defects of the 2026-12-08 bug hunt (findings 12 to 15; docs/PRD.md 28.2a, 28.5).
Made-up hosts only; no network, no live browser."""

import pytest

from app import db
from app.jobsearch.browser import camoufox
from app.jobsearch.employers import resolve
from app.jobsearch.fetch import host_stops, robots_kept
from tests.jobsearch import test_look_for_system as look_tests
from tests.jobsearch.example_world import example_world  # noqa: F401
from tests.jobsearch.test_look_for_system import _employer
from tests.support import OWNER

browser = look_tests.browser  # the page-browser fake of the look tests
pytestmark = pytest.mark.usefixtures("example_world")
PAGE_ONLY = "https://careers.pageonly.example/jobs"


class _Plain:
    """A fetcher that records every plain request it is asked for."""

    def __init__(self):
        self.asked: list[str] = []

    async def get(self, url, *a, **k):
        self.asked.append(url)
        raise AssertionError("a plain request was sent")


async def test_the_plain_careers_read_sends_nothing_to_a_host_of_a_page_only_system(js, monkeypatch):
    monkeypatch.setattr(robots_kept, "page_only", lambda host: host == "careers.pageonly.example")
    async with db.session_factory()() as session:
        await _employer(session, "Page Only Co", PAGE_ONLY)
        fetch = _Plain()
        out = await resolve.from_pages(session, OWNER, fetch)
        assert fetch.asked == [] and out["read"] == 0


def _driver_with(monkeypatch, status, check):
    """A page browser whose every page answers `status` with a bot check of kind `check` met."""
    import contextlib

    class Driver:
        async def navigate(self, tab, url):
            return camoufox.Navigated(status, url, [], check=check)

        async def scroll(self, tab, fraction, rng=None):
            return True

        async def evaluate(self, tab, expression):
            return "<html>nothing here</html>"

    class Shared:
        @contextlib.asynccontextmanager
        async def tab(self, host):
            yield Driver(), object()

    monkeypatch.setattr(camoufox, "shared", lambda: Shared())
    monkeypatch.setattr(camoufox, "installed", lambda: True)


@pytest.fixture
def recorded(monkeypatch):
    got: dict[str, list] = {"refusal": [], "rest": []}

    async def refusal(url, status, why, via=None, path="page"):
        got["refusal"].append((status, via))

    async def rest(host, why):
        got["rest"].append(host)

    monkeypatch.setattr(host_stops, "record_fetch_refusal", refusal)
    monkeypatch.setattr(host_stops, "record_fetch_rest", rest)
    return got


async def test_a_bot_check_that_cleared_by_itself_after_a_403_is_no_refusal(js, monkeypatch, recorded):
    _driver_with(monkeypatch, 403, camoufox.CLEARED)
    async with db.session_factory()() as session:
        e = await _employer(session)
        out = await resolve.look(session, OWNER)
        assert recorded == {"refusal": [], "rest": []} and out["looked"] == 1
        assert resolve.LOOK in e.sources


async def test_a_bot_check_that_stayed_is_still_a_refusal(js, monkeypatch, recorded):
    _driver_with(monkeypatch, 403, camoufox.STAYS)
    async with db.session_factory()() as session:
        await _employer(session)
        await resolve.look(session, OWNER)
        assert recorded["refusal"] == [(403, "camoufox")] and recorded["rest"] == []


async def test_a_bare_429_on_a_careers_page_rests_the_host_and_counts_no_refusal(js, monkeypatch, recorded):
    _driver_with(monkeypatch, 429, None)
    async with db.session_factory()() as session:
        await _employer(session)
        await resolve.look(session, OWNER)
        assert recorded["refusal"] == [] and recorded["rest"] == ["careers.acme.example"]


async def test_a_403_on_a_careers_page_is_still_a_refusal(js, monkeypatch, recorded):
    _driver_with(monkeypatch, 403, None)
    async with db.session_factory()() as session:
        await _employer(session)
        await resolve.look(session, OWNER)
        assert recorded["refusal"] == [(403, None)] and recorded["rest"] == []


async def test_a_page_let_go_twice_in_a_row_marks_both_so_the_next_pass_starts_elsewhere(js, monkeypatch, browser):
    async def let_go(url):
        raise resolve.PageLetGo("held its tab")

    async def line_up(url):
        return False

    monkeypatch.setattr(resolve, "_page_of", let_go)
    monkeypatch.setattr(resolve, "_own_line_down", line_up)
    async with db.session_factory()() as session:
        a = await _employer(session, "Alpha Co", "https://careers.a.example/jobs")
        b = await _employer(session, "Bravo Co", "https://careers.b.example/jobs")
        out = await resolve.look(session, OWNER)
        assert out["ended"] == "unavailable"
        assert resolve.LOOK in a.sources and resolve.LOOK in b.sources
        assert "skipped" not in out


# --- the 3.0.0 fixes: a crash is not retried all night, a refusal is kept under the host that answered ---------------


async def test_a_crashed_page_is_not_looked_at_again_that_day_and_the_pass_goes_on(js, monkeypatch, browser):
    from app.jobsearch.browser import code as bc

    asked: list[str] = []

    async def page_of(url):
        asked.append(url)
        if "crashy" in url:
            raise bc.PageCrashed("the tab died")
        return url, [], None, "<html>nothing here</html>", 200

    monkeypatch.setattr(resolve, "_page_of", page_of)
    async with db.session_factory()() as session:
        a = await _employer(session, "Alpha Co", "https://careers.crashy.example/jobs")
        b = await _employer(session, "Bravo Co", "https://careers.fine.example/jobs")
        out = await resolve.look(session, OWNER)
        assert "ended" not in out and out["looked"] == 1 and resolve.LOOK in b.sources
        assert resolve.LOOK not in a.sources  # a first crash settles nothing: it waits for a later day
        asked.clear()
        again = await resolve.look(session, OWNER)
        assert asked == [] and again["looked"] == 0


async def test_a_page_that_crashes_on_a_later_day_too_is_settled_with_the_note(js, monkeypatch, browser):
    import datetime as dt

    from app.jobsearch.browser import code as bc

    async def page_of(url):
        raise bc.PageCrashed("the tab died")

    monkeypatch.setattr(resolve, "_page_of", page_of)
    async with db.session_factory()() as session:
        a = await _employer(session, "Alpha Co", "https://careers.crashy.example/jobs")
        await resolve.look(session, OWNER)
        today = resolve.owner_today()
        monkeypatch.setattr(resolve, "owner_today", lambda *args: today + dt.timedelta(days=1))
        await resolve.look(session, OWNER)
        assert a.sources[resolve.LOOK]["note"] == bc.CRASH_TWICE_NOTE and resolve.looked(a)


async def test_no_tab_at_all_still_ends_the_pass_as_unavailable(js, monkeypatch, browser):
    from app.jobsearch.browser import code as bc

    async def page_of(url):
        raise bc.BrowserUnavailable("no tab")

    monkeypatch.setattr(resolve, "_page_of", page_of)
    async with db.session_factory()() as session:
        await _employer(session, "Alpha Co", "https://careers.a.example/jobs")
        assert (await resolve.look(session, OWNER))["ended"] == "unavailable"


async def test_a_refusal_after_a_redirect_is_recorded_under_the_answering_host(js, monkeypatch):
    seen: list[str] = []

    async def refusal(url, status, why, via=None, path="page"):
        seen.append(url)

    async def page_of(url):
        return "https://other.answering.example/login", [], "answered 403", "", 403

    monkeypatch.setattr(host_stops, "record_fetch_refusal", refusal)
    monkeypatch.setattr(resolve, "_page_of", page_of)
    async with db.session_factory()() as session:
        await _employer(session)
        await resolve.look(session, OWNER)
    assert seen == ["https://other.answering.example/login"]
