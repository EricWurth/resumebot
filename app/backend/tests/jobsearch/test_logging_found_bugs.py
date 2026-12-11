"""Four bugs found while reading the code for the 2.48.0 logging work: a robots.txt that could not be read was asked
again after every restart (its unread mark lived in memory only), and a stayed bot check was written up as "answered
202" though the site gave no such answer. The other two (a control-click load counted twice, a bare 403 on a posting
not counted at all) have their tests in `test_camoufox_page_driver.py` and `test_posting_403_is_not_a_refusal.py`; the
night line's count of postings gone is here.
Made-up hosts; a fake transport and injected clocks; no network, no sleeps."""

import logging
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app import db
from app.jobsearch import adapters
from app.jobsearch.browser import camoufox
from app.jobsearch.browser.recipes import person, tab_backend
from app.jobsearch.fetch import host_stops, polite, refusal_log, robots_kept
from app.sites import registry
from tests.jobsearch.test_robots_kept_for_the_app import HOST, MAINTENANCE, PAGE, TXT, Site
from tests.support import DEFAULT_OWNER as OWNER

PRIVATE = f"https://{HOST}/private/x"
DAY = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


@pytest.fixture
async def stored(js):
    async with db.session_factory()() as session:
        await host_stops.load(session, OWNER)
    yield
    host_stops.reset()


@pytest.fixture
def wall(monkeypatch):
    """The wall clock the unread mark is dated by."""
    now = [DAY]
    monkeypatch.setattr(robots_kept, "utc_now", lambda: now[0])
    yield now
    refusal_log.new_night("none")


# --- (a) robots.txt asked again after a restart -----------------------------------------------------------------------


@pytest.mark.parametrize(("status", "text"), [(200, MAINTENANCE), (429, "slow down"), (503, "down")])
async def test_a_robots_txt_that_cannot_be_read_is_not_asked_again_after_a_restart(stored, wall, status, text):
    """Old: the unread mark was in memory only, so each restart (hourly, and when idle) asked again. New: the day's
    mark is kept in the data (found 2026-12-01 in the engine log)."""
    site = Site(robots_status=status, text=text)
    assert await site.fetcher().allows(PRIVATE) is True
    polite.forget_robots()  # a restart: nothing held in memory
    assert await site.fetcher().allows(PRIVATE) is True
    assert site.robots_reads == 1


async def test_the_mark_ends_with_the_search_day(stored, wall):
    site = Site(robots_status=503)
    refusal_log.new_night("2026-12-01")
    await site.fetcher().allows(PRIVATE)
    polite.forget_robots()
    wall[0] += timedelta(minutes=5)
    refusal_log.new_night("2026-12-02")  # a new search day
    site.status, site.text = 200, "User-agent: *\nDisallow: /\n"
    assert await site.fetcher().allows(PRIVATE) is False, "asked again, and its Disallow is honoured"
    assert site.robots_reads == 2


async def test_the_mark_ends_after_the_unread_seconds(stored, wall):
    site = Site(robots_status=503)
    await site.fetcher().allows(PRIVATE)
    polite.forget_robots()
    wall[0] += timedelta(seconds=polite.UNREAD_SECONDS - 60)
    await site.fetcher().allows(PRIVATE)
    assert site.robots_reads == 1, "still inside the span"
    polite.forget_robots()
    wall[0] += timedelta(seconds=120)
    await site.fetcher().allows(PRIVATE)
    assert site.robots_reads == 2


@pytest.mark.parametrize("later", [200, 404])
async def test_a_later_answer_replaces_the_mark_and_is_kept_as_before(stored, wall, later):
    site = Site(robots_status=503)
    await site.fetcher().allows(PRIVATE)
    polite.forget_robots()
    wall[0] += timedelta(days=1)
    site.status, site.text = later, TXT
    await site.fetcher().allows(PRIVATE)
    assert site.robots_reads == 2
    polite.forget_robots()
    assert await site.fetcher().allows(PRIVATE) is (later == 404), "the kept copy is followed, never asked again"
    wall[0] += timedelta(days=30)
    polite.forget_robots()
    await site.fetcher().allows(PAGE)
    assert site.robots_reads == 2


@pytest.mark.parametrize("status", [200, 404])
async def test_a_kept_file_or_a_kept_none_is_not_asked_again_after_the_memory_goes(stored, wall, status):
    site = Site(robots_status=status)
    await site.fetcher().allows(PAGE)
    polite.forget_robots()
    await site.fetcher().allows(PAGE)
    assert site.robots_reads == 1


async def test_learning_a_host_does_not_ask_one_whose_mark_is_kept(stored, wall):
    site = Site(robots_status=503)
    await site.fetcher().allows(PAGE)
    polite.forget_robots()
    assert await robots_kept.learn([PAGE], site.fetcher()) == 0
    assert site.robots_reads == 1


# --- (d) no made-up 202 in the stop line -----------------------------------------------------------------------------


def _backend(heard_status: int | None):
    """A tab backend whose page heard `heard_status` for its document (None: nothing), then a check that stayed."""
    page = SimpleNamespace(on=lambda *_: None, url=f"https://{HOST}/jobs")
    backend = tab_backend.CamoufoxBackend(SimpleNamespace(), page)
    if heard_status is not None:
        backend._seen.append(backend._entry(heard_status, page.url, "Document"))
    got = camoufox.Navigated(status=heard_status or 0, url=page.url, check=camoufox.STAYS)
    backend._record(got, 0, page.url)
    return backend


async def test_a_stayed_check_on_a_200_page_is_not_written_up_as_a_202(stored):
    t = SimpleNamespace(refused_at=None, backend=_backend(200))
    error = await person._refuse(SimpleNamespace(), t, PAGE, 202, via="recipe")
    assert "202" not in str(error) and str(error) == f"{HOST} showed a bot check"


async def test_a_real_202_challenge_may_be_named(stored):
    t = SimpleNamespace(refused_at=None, backend=_backend(202))
    error = await person._refuse(SimpleNamespace(), t, PAGE, 202, via="recipe")
    assert "answered 202" in str(error)


async def test_one_stayed_check_still_pauses_the_board_as_before(stored):
    t = SimpleNamespace(refused_at=None, backend=_backend(200))
    await person._refuse(SimpleNamespace(), t, PAGE, 202, via="recipe")
    assert host_stops.stopped_reason(PAGE) is not None


def test_the_stand_in_entry_is_tagged_and_a_heard_one_is_not():
    assumed = [r for r in _backend(200).requests() if r["status"] == tab_backend.CHECK_STATUS]
    assert assumed and all(r.get("assumed") for r in assumed)
    heard = [r for r in _backend(202).requests() if not r.get("assumed")]
    assert heard and heard[0]["status"] == 202


# --- (c) the night line's count of postings gone ----------------------------------------------------------------------


@pytest.fixture
def system(monkeypatch):
    boards = {"sysa.test": SimpleNamespace(key="sysa", name="Sysa", kind="job_system", public_api=True)}
    monkeypatch.setattr(registry, "for_host", lambda host: next(
        (r for d, r in boards.items() if (host or "").lower() == d or (host or "").lower().endswith("." + d)), None))
    monkeypatch.setitem(adapters.ADAPTERS, "sysa", object())
    refusal_log.new_night("a")
    yield
    refusal_log.new_night("none")


def test_a_job_systems_night_line_ends_with_its_postings_gone_only_when_there_are_some(system):
    refusal_log.sent("acme.sysa.test")
    assert not refusal_log.night_line("system:sysa").endswith("postings gone")
    refusal_log.gone("acme.sysa.test")
    refusal_log.gone("beta.sysa.test")
    assert refusal_log.night_line("system:sysa").endswith(", 2 postings gone")


def test_only_the_first_posting_gone_of_a_host_is_logged_each_night(caplog):
    caplog.set_level(logging.INFO)
    refusal_log.new_night("g1")
    for _ in range(3):
        refusal_log.gone("plain.example")
    assert refusal_log.gone_count("plain.example") == 3
    lines = [r.getMessage() for r in caplog.records if "posting_gone" in r.getMessage()]
    assert len(lines) == 1
    refusal_log.new_night("g2")
    assert refusal_log.gone_count("plain.example") == 0
    refusal_log.new_night("none")
