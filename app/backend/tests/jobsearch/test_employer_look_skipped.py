"""An employer whose careers-page look was skipped (its host is stopped, the page browser is gone) is reported by
`resolve.look` as `skipped`, never as looked at (docs/PRD.md 28.2a). Made-up hosts only."""

import pytest

from app import db
from app.jobsearch.employers import resolve
from app.jobsearch.fetch import host_stops
from tests.jobsearch import test_look_for_system as look_tests
from tests.jobsearch.example_world import example_world  # noqa: F401
from tests.jobsearch.test_look_for_system import CAREERS, _employer
from tests.support import OWNER

browser = look_tests.browser  # the page-browser fake of the look tests
pytestmark = pytest.mark.usefixtures("example_world")
STOPPED = "https://careers.stopped.example/jobs"


async def test_an_employer_on_a_stopped_host_is_skipped_and_the_others_are_looked_at(js, monkeypatch, browser):
    real = host_stops.stopped_reason
    monkeypatch.setattr(host_stops, "stopped_reason",
                        lambda url, now=None: "a refusal" if "stopped.example" in url else real(url, now))
    async with db.session_factory()() as session:
        fine = await _employer(session, "Fine Co", CAREERS)
        held = await _employer(session, "Held Co", STOPPED)
        out = await resolve.look(session, OWNER)
        assert out["looked"] == 1 and out["skipped"] == [held.id] and fine.id not in out["skipped"]
        assert resolve.LOOK in fine.sources and resolve.LOOK not in (held.sources or {})
        assert browser.opened == [CAREERS]


async def test_a_pass_that_ends_early_skips_the_employer_it_stopped_at_and_every_one_after(js, monkeypatch, browser):
    from app.jobsearch.browser import code as bc

    async def gone(url):
        raise bc.BrowserUnavailable("the page browser is gone")

    monkeypatch.setattr(resolve, "_page_of", gone)
    async with db.session_factory()() as session:
        a = await _employer(session, "Alpha Co", "https://careers.a.example/jobs")
        b = await _employer(session, "Bravo Co", "https://careers.b.example/jobs")
        out = await resolve.look(session, OWNER)
        assert out["ended"] == "unavailable" and out["looked"] == 0
        assert set(out["skipped"]) == {a.id, b.id}


async def test_a_page_that_would_not_load_stays_looked_and_nothing_is_skipped(js, monkeypatch, browser):
    async def would_not(url):
        raise resolve.PageWouldNotLoad("timeout")

    async def line_up(url):
        return False

    monkeypatch.setattr(resolve, "_page_of", would_not)
    monkeypatch.setattr(resolve, "_own_line_down", line_up)
    async with db.session_factory()() as session:
        e = await _employer(session)
        out = await resolve.look(session, OWNER)
        assert "skipped" not in out and e.sources[resolve.LOOK]["found"] is False
