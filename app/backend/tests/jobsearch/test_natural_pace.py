"""The natural pace is every site's default (the owner, 2026-11-20): the pure draw (`fetch/natural.py`), the per-domain
state the browser's page turns keep, the posting page's scroll, and the random wait around a plain HTTP read's pace.
A seeded generator everywhere, no sleeps, every site made up."""

import importlib.util
import json
import random
import shutil
import statistics
from datetime import UTC, datetime, timedelta

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, select, text

from app import db
from app.jobsearch.browser import code as browser_code
from app.jobsearch.browser import dwell
from app.jobsearch.browser import items as bd
from app.jobsearch.fetch import natural, polite
from app.jobsearch.models import ReadGroup
from app.sites import registry
from tests.support import DEFAULT_OWNER as OWNER

NOW = datetime(2026, 11, 20, 22, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def real_pace(monkeypatch):
    """The conftest's fixed 8 seconds is put back to the natural numbers."""
    monkeypatch.setattr(natural, "GAP_SECONDS", (45.0, 150.0))
    monkeypatch.setattr(natural, "BREAK_EVERY", (4, 7))


# --- the pure draw ----------------------------------------------------------------------------------------------------


def test_gaps_are_45_to_150_seconds_and_a_break_of_3_to_8_minutes_follows_every_4_to_7_pages():
    rng, state, since, breaks = random.Random(7), natural.State(), 0, 0
    for _ in range(300):
        seconds, state = natural.next_gap(state, rng)
        if seconds >= 180:
            assert 180 <= seconds <= 480 and 4 <= since <= 7, "a break comes after 4 to 7 pages"
            since, breaks = 0, breaks + 1
        else:
            assert 45 <= seconds <= 150
            since += 1
    assert breaks > 30


def test_each_break_draws_the_next_run_of_pages_again():
    rng, state, runs, since = random.Random(3), natural.State(), [], 0
    for _ in range(400):
        seconds, state = natural.next_gap(state, rng)
        if seconds >= 180:
            runs.append(since)
            since = 0
        else:
            since += 1
    assert set(runs) == {4, 5, 6, 7}


def test_a_posting_page_is_scrolled_in_4_to_8_steps_of_half_to_nine_tenths_a_window_with_2_to_6_seconds_between():
    for seed in range(20):
        steps = natural.dwell_steps(random.Random(seed))
        assert 4 <= len(steps) <= 8
        assert all(0.5 <= f <= 0.9 and 2.0 <= p <= 6.0 for f, p in steps)


def test_a_wheel_step_is_small_notches_that_add_up_to_it():
    notches = natural.wheel_deltas(600, random.Random(1))
    assert len(notches) >= 5 and all(0 < n <= 120 for n in notches) and abs(sum(notches) - 600) < 1e-6


def test_a_plain_reads_wait_is_never_shorter_than_its_pace_and_still_varies():
    rng = random.Random(5)
    drawn = [natural.wait_factor(rng) for _ in range(4000)]
    assert min(drawn) >= 1.0 and max(drawn) <= 2.0 and len(set(drawn)) > 1000
    assert abs(statistics.mean(drawn) - 1.5) < 0.03
    runbook = [natural.wait_factor(rng, runbook=True) for _ in range(500)]
    assert min(runbook) >= 1.0 and max(runbook) <= 1.5 and len(set(runbook)) > 400
    assert natural.wait_factor(rng, held=True) == 1.0, "a site's own ask stands"


# --- the page turns of every domain -----------------------------------------------------------------------------------


async def _turn(domain: str, at: datetime, rng: random.Random) -> float:
    async with db.session_factory()() as session:
        wait = await bd.page_turn(session, OWNER, domain, at, rng)
        await session.commit()
    return wait


async def _state(domain: str) -> tuple[int, int]:
    async with db.session_factory()() as session:
        row = await session.scalar(select(ReadGroup).where(ReadGroup.group_key == domain))
        assert row is not None
        return row.pages_since_break, row.break_after


async def test_every_domain_keeps_its_own_count_and_gets_gaps_then_a_break(js, real_pace):
    rng, at = random.Random(11), NOW
    waits = []
    for _ in range(12):
        wait = await _turn("alpha.test", at, rng)
        waits.append(wait)
        at += timedelta(seconds=wait)
    assert waits[0] == 0.0, "the first page of a quiet domain loads now"
    assert all(45 <= w <= 150 or 180 <= w <= 480 for w in waits[1:])
    assert any(w >= 180 for w in waits[1:]), "a break came in twelve pages"
    pages, due = await _state("alpha.test")
    assert 0 <= pages <= due <= 7
    assert await _turn("beta.test", NOW, rng) == 0.0, "another domain's pages are its own"
    assert (await _state("beta.test"))[0] == 1


async def test_a_runbooks_slower_pace_is_never_undercut(js, real_pace, monkeypatch):
    monkeypatch.setattr(registry, "pace_for_domain", lambda d: 600.0 if d == "slow.test" else 0.0)
    rng = random.Random(2)
    await _turn("slow.test", NOW, rng)
    assert await _turn("slow.test", NOW, rng) == 600.0


async def test_the_heartbeat_of_a_queue_session_waits_the_natural_gap(js, real_pace):
    rng = random.Random(4)
    await _turn("gamma.test", NOW, rng)
    wait = await _turn("gamma.test", NOW + timedelta(seconds=1), rng)
    assert 44 <= wait <= 149


# --- the scroll of a posting's page -----------------------------------------------------------------------------------


class _Page:
    """A DevTools stand-in for a page `height` tall in a window `window` tall."""

    def __init__(self, height=6000, window=800, fail_wheel=False):
        self.height, self.window, self.y, self.events, self.fail_wheel = height, window, 0.0, [], fail_wheel

    async def call(self, method, params=None, session_id=None):
        self.events.append(method)
        if method == "Input.dispatchMouseEvent":
            if self.fail_wheel:
                raise browser_code.BrowserUnavailable("no")
            assert params["type"] == "mouseWheel", "no click, only the wheel"
            self.y += params["deltaY"]
            return {}
        return {"result": {"value": json.dumps({"w": 1200, "h": self.window,
                                                "bottom": self.y + self.window >= self.height - 2})}}


async def _scroll(page, seed=1):
    pauses = []

    async def sleep(seconds):
        pauses.append(seconds)

    made = await dwell.scroll(page, "sid", random.Random(seed), sleep)
    return made, pauses


async def test_a_posting_page_is_scrolled_down_with_small_wheel_events_and_never_clicked():
    page = _Page()
    made, pauses = await _scroll(page)
    assert 4 <= made <= 8 and page.y > 0
    assert page.events.count("Input.dispatchMouseEvent") > made * 4, "each step is several small notches"
    assert set(page.events) <= {"Runtime.evaluate", "Input.dispatchMouseEvent"}
    assert any(2.0 <= p <= 6.0 for p in pauses)


async def test_the_scroll_stops_at_the_bottom_of_a_short_page():
    page = _Page(height=1000)
    made, _ = await _scroll(page)
    assert made < 4 and page.y + page.window >= 998


async def test_a_scroll_that_fails_never_stops_the_read():
    assert await _scroll(_Page(fail_wheel=True)) == (0, [pause for pause in ()])


# --- plain HTTP reads -------------------------------------------------------------------------------------------------


async def test_a_plain_reads_wait_is_drawn_around_the_pace_but_a_sites_own_ask_stands(monkeypatch):
    fetch = polite.Fetcher(per_host_seconds=1.0)
    monkeypatch.setattr(polite, "RNG", random.Random(9))
    monkeypatch.setattr(registry, "pace_for_host", lambda host, default=1.0: default)
    drawn = [fetch._factor("feed.test") for _ in range(50)]
    assert len(set(drawn)) > 40 and all(1.0 <= f <= 2.0 for f in drawn)
    fetch._slowed["slow.test"] = 5.0
    assert fetch._factor("slow.test") == 1.0, "a slow-down this run is not shortened"
    await fetch.close()


async def test_a_runbooks_pace_is_drawn_in_the_narrow_range(monkeypatch):
    fetch = polite.Fetcher(per_host_seconds=1.0)
    monkeypatch.setattr(polite, "RNG", random.Random(9))
    monkeypatch.setattr(registry, "pace_for_host", lambda host, default=1.0: 3.0)
    assert all(1.0 <= fetch._factor("feed.test") <= 1.5 for _ in range(50))
    await fetch.close()


# --- the migration ----------------------------------------------------------------------------------------------------

_path = db.BACKEND_DIR / "migrations" / "versions" / "0178_natural_pace_state.py"
_spec = importlib.util.spec_from_file_location("migration_0178", _path)
m = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(m)


def test_the_migration_adds_the_two_counts_at_zero_and_a_second_run_changes_nothing(tmp_path, schema_template):
    shutil.copyfile(schema_template, tmp_path / "a.db")
    engine = create_engine(f"sqlite:///{(tmp_path / 'a.db').as_posix()}")
    with engine.begin() as connection:
        connection.execute(text("ALTER TABLE js_browser_domains DROP COLUMN pages_since_break"))
        connection.execute(text("ALTER TABLE js_browser_domains DROP COLUMN break_after"))
        connection.execute(text("INSERT INTO js_browser_domains (id, owner, domain, blocks) "
                                "VALUES ('00000000000000000000000000000001', 'o', 'a.test', 0)"))
        with Operations.context(MigrationContext.configure(connection)):
            m.upgrade()
            m.upgrade()
        assert connection.execute(text("SELECT pages_since_break, break_after FROM js_browser_domains")).one() == (0, 0)
